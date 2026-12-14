"""An isolated, offline SDK example with real file tools and a separate verifier."""

import asyncio
from pathlib import Path
from uuid import uuid4

from researchpilot import AgentRuntime, ToolRegistry
from researchpilot.api.service import SAMPLE
from researchpilot.models.offline import OfflineProvider, classify
from researchpilot.tools.workspace import register_workspace
from researchpilot.verification import VerifierAgent


async def main():
    workspace = Path(".local") / "sdk-demo" / uuid4().hex
    workspace.mkdir(parents=True)
    (workspace / "sales.csv").write_text(SAMPLE, encoding="utf8")
    goal = "分析 sales.csv 并按地区生成报告"
    registry = ToolRegistry()
    events = []

    async def approve(name, args):
        return (
            name == "write_file"
            and args["path"] == "report.md"
            and not (workspace / "report.md").exists()
        )

    policy = register_workspace(
        registry,
        workspace,
        "agent",
        "standard",
        approve,
        lambda tool, info: print(tool, info["status"]),
        allowed_paths={"read_file": "sales.csv", "write_file": "report.md"},
    )
    model = OfflineProvider(classify(goal) | {"group_by": "region"})
    try:
        result = await AgentRuntime(model, registry, emit=events.append).run(goal)
        if result.status != "completed":
            raise RuntimeError(result.status)
        names = {
            e.data["call_id"]: e.data["name"]
            for e in events
            if e.kind == "tool.requested"
        }
        completed = [
            names[e.data["call_id"]]
            for e in events
            if e.kind == "tool.completed" and e.data["ok"]
        ]
        verdict = await VerifierAgent(workspace, policy=policy).verify(
            goal,
            result.answer,
            {"kind": "report", "tools": completed, "group_by": "region"},
        )
        print(workspace.resolve(), result.model_calls, result.tool_calls)
        print(result.answer)
        print(verdict)
        assert verdict["status"] == "PASSED"
        report = (workspace / "report.md").read_text(encoding="utf8")
        assert (
            report
            == "# 销售报告\n合计：3763.00\n华东：2083.00\n华北：715.00\n华南：965.00\n"
        )
    finally:
        policy.revoke()


if __name__ == "__main__":
    asyncio.run(main())
