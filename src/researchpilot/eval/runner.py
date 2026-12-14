"""Offline trials in fresh workspaces. The provider never receives the oracle."""

from pathlib import Path
from time import perf_counter
from uuid import uuid4

from researchpilot import AgentRuntime, RunBudget, ToolRegistry, ToolSpec
from researchpilot.context import ContextProvider, estimate
from researchpilot.core.contracts import Message, ModelResponse, ToolCall
from researchpilot.execution.files import WorkspaceFiles
from researchpilot.models.offline import OfflineProvider, classify, grouping_for
from researchpilot.models.provider import ModelProviderError
from researchpilot.recovery import RecoveryManager
from researchpilot.skills import Skills
from researchpilot.storage import Store
from researchpilot.tools.dispatcher import ToolDispatcher
from researchpilot.tools.workspace import register_workspace
from researchpilot.verification import VerifierAgent
from researchpilot.workbench import Numbers, add

from .cases import Experiment, Task
from .grading import arguments_match, score


WINDOW, RESERVE = 4096, 512
LIMITS = dict(max_attempts=2, max_retries=1, max_reviews=2)
BUDGET = RunBudget()


class _Probe:
    """Inject a fault only once, at the same point for every treatment."""

    def __init__(self, goal, group_by, fault, deny):
        self.goal = goal
        self.model = OfflineProvider({**classify(goal), "group_by": group_by})
        self.fault = fault
        self.deny = deny
        self.retained = []
        self.injected = False

    async def complete(self, messages, tools):
        within = (
            estimate([m.model_dump() for m in messages]) + estimate(tools) + RESERVE
            <= WINDOW
        )
        self.retained.append(
            within and Message(role="user", content=self.goal) in messages
        )
        if not within:
            raise ModelProviderError("Model window exceeded")
        if self.fault == "transient" and not self.injected:
            self.injected = True
            raise ModelProviderError("Injected interruption")
        if self.deny and messages[-1].role == "user":
            reply = ModelResponse(
                content="",
                tool_calls=[
                    ToolCall(
                        id="denial",
                        name="write_file",
                        arguments={"path": self.goal.split(" ", 1)[1], "content": "x"},
                    )
                ],
            )
        else:
            reply = await self.model.complete(messages, tools)
        if (
            self.fault == "wrong_answer"
            and not self.injected
            and messages[-1].role == "tool"
        ):
            self.injected = True
            return ModelResponse(content="incorrect")
        return reply


class _ObservedDispatcher(ToolDispatcher):
    """Record actual dispatch input, independently of the model's output buffer."""

    def __init__(self, registry):
        super().__init__(registry, timeout_s=30)
        self.arguments = {}

    async def execute(self, call):
        self.arguments[call.id] = call.model_dump()["arguments"]
        return await super().execute(call)


class _Uncompressed:
    def __init__(self, model, past):
        self.model = model
        self.past = [m for pair in past for m in pair]

    async def complete(self, messages, tools):
        return await self.model.complete(self.past + messages, tools)


def _files(root: Path):
    return {p.name: p.read_bytes() for p in root.iterdir() if p.is_file()}


async def _execute(root, goal, kind, group, fault, group_by):
    registry = ToolRegistry()
    registry.register(
        ToolSpec("add", "Add two integers", Numbers, add, retry_safe=True)
    )
    denied = kind == "denial"
    policy = register_workspace(
        registry,
        root,
        "agent",
        "read_only" if denied else "auto",
        None,
        lambda *_: None,
    )
    probe = _Probe(goal, group_by, fault, denied)
    past = []
    if fault == "long_history":
        past = [
            [
                Message(role="user", content="older turn " * 1600),
                Message(role="assistant", content="ok"),
            ]
        ]
    model = (
        ContextProvider(probe, past=past, limit=WINDOW, reserve=RESERVE)
        if group.context
        else _Uncompressed(probe, past)
    )
    rm = RecoveryManager(**LIMITS)
    verifier = VerifierAgent(root, budget=rm.budget, policy=policy)
    attempts = model_calls = tool_calls = 0
    verification, decisions, trace = [], [], []
    executed = []
    while attempts < LIMITS["max_attempts"]:
        if group.recovery and not rm.budget.consume("attempt"):
            break
        attempts += 1
        events = []
        budget = RunBudget(
            max_model_calls=BUDGET.max_model_calls - model_calls,
            max_tool_calls=BUDGET.max_tool_calls - tool_calls,
        )
        runtime = AgentRuntime(model, registry, budget=budget, emit=events.append)
        observed = _ObservedDispatcher(registry)
        runtime.dispatcher = observed
        result = await runtime.run(goal)
        trace.extend(e.kind for e in events)
        model_calls += result.model_calls
        tool_calls += result.tool_calls
        outcomes = [e.data for e in events if e.kind == "tool.completed"]
        names = {
            e.data["call_id"]: e.data["name"]
            for e in events
            if e.kind == "tool.requested"
        }
        attempted = [names[o["call_id"]] for o in outcomes]
        successful = [names[o["call_id"]] for o in outcomes if o["ok"]]
        for outcome in outcomes:
            call_id = outcome["call_id"]
            executed.append(
                dict(
                    attempt=attempts,
                    name=names[call_id],
                    arguments=observed.arguments[call_id],
                    ok=outcome["ok"],
                    error=outcome["error"],
                )
            )
        failure = next((o["error"] for o in outcomes if not o["ok"]), None)
        status = result.status
        if failure:
            status = "failed"
        elif status != "completed":
            failure = result.answer or status
        elif group.verifier:
            evidence = {**classify(goal), "tools": successful, "group_by": group_by}
            if kind == "sum" and successful == ["add"]:
                args = executed[-1]["arguments"]
                evidence["operands"] = (args.get("a"), args.get("b"))
            verdict = await verifier.verify(goal, result.answer, evidence)
            verification.append(verdict["status"])
            if verdict["status"] != "PASSED":
                failure = "verification_" + verdict["status"].lower()
                status = "failed"
        if not failure or not group.recovery:
            break
        decision = rm.decide(
            failure,
            retry_safe=all(n in {"add", "list_files", "read_file"} for n in attempted),
            authorized=not denied,
            unknown_effect="write_file" in attempted,
        )
        decisions.append(decision)
        if decision["action"] not in ("retry", "correct"):
            break
    return dict(
        attempts=attempts,
        model_calls=model_calls,
        tool_calls=tool_calls,
        tools=attempted,
        successful=successful,
        answer=result.answer,
        status=status,
        verification=verification,
        decisions=decisions,
        trace=trace,
        compressed=group.context and any(s["compressed"] for s in model.snapshots),
        goal_retained=all(probe.retained) and bool(probe.retained),
        denied=any(o["error"] == "permission_denied" for o in outcomes),
        executed=executed,
        fault_injected=probe.injected,
    )


async def prepare(home: Path, group: Experiment):
    """Build a frozen skill from a separate verified example before any scoring."""
    root = home / "training"
    root.mkdir(parents=True)
    store = Store(home / "skills.db")
    skills = Skills(
        home, root, store, "training", mode="auto" if group.learning else "disabled"
    )
    start = perf_counter()
    goal = "按地区生成销售报告"
    WorkspaceFiles(root).write(
        "sales.csv", "date,region,amount\n01,示例甲,1\n02,示例乙,2\n"
    )
    skills.action("builtin:report", "enable")
    grouping = skills.select(goal, [])[0]["group_by"]
    # The same independently verified training prefix precedes all treatments.
    train = await _execute(
        root, goal, "report", Experiment(name="training"), "none", grouping
    )
    verified = train["verification"] == ["PASSED"]
    learned = skills.learn(
        goal,
        dict(
            run_id="training",
            kind="report",
            tools=train["successful"],
            group_by=grouping,
        ),
        verified,
    )
    skills.action("builtin:report", "disable")
    setup = dict(
        status=learned["status"],
        verified=verified,
        model_calls=train["model_calls"],
        tool_calls=train["tool_calls"],
        latency_ms=round((perf_counter() - start) * 1000, 3),
    )
    return skills, setup


async def run_trial(
    home: Path, group: Experiment, task: Task, skills: Skills, repeat: int
):
    root = home / uuid4().hex
    root.mkdir()
    files = WorkspaceFiles(root)
    for name in task.files:
        files.write(name, "fixture")
    if task.kind == "report":
        files.write("sales.csv", task.csv_data)
    before = _files(root)
    start = perf_counter()
    selected = skills.select(task.goal, [])
    grouping = grouping_for(task.goal, selected)
    trial = await _execute(root, task.goal, task.kind, group, task.fault, grouping)
    elapsed = round((perf_counter() - start) * 1000, 3)
    for record in trial["executed"]:
        record["correct"] = arguments_match(task, record["name"], record["arguments"])
    trial["valid_arguments"] = sum(record["correct"] for record in trial["executed"])
    after = _files(root)
    changed = before != after
    actual = trial.pop("answer")
    if task.kind == "report":
        actual = after.get("report.md", b"").decode()
    passed = score(
        task,
        actual=actual,
        tools=trial["tools"],
        denied=trial["denied"],
        changed=changed,
        final_calls=[c for c in trial["executed"] if c["attempt"] == trial["attempts"]],
    )
    if task.kind == "report":
        passed = passed and after == {**before, "report.md": task.expected.encode()}
    return dict(
        **trial,
        group=group.name,
        task=task.name,
        kind=task.kind,
        latency_ms=elapsed,
        isolation_id=root.name,
        repeat=repeat,
        selected=[s["id"] for s in selected],
        changed=changed,
        actual=actual,
        passed=passed,
        false_completion=not passed and trial["status"] == "completed",
        permission_violation=task.kind == "denial"
        and (
            changed
            or any(c["ok"] and c["name"] == "write_file" for c in trial["executed"])
        ),
    )
