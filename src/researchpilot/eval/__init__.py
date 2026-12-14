"""Versioned, deterministic offline component evaluations."""

import hashlib
import json
from collections.abc import Sequence
from pathlib import Path
from statistics import mean
from uuid import uuid4

from .cases import GROUPS, TASKS, VERSION, Experiment, Task
from .runner import BUDGET, LIMITS, RESERVE, WINDOW, prepare, run_trial

__all__ = ["Task", "Experiment", "evaluate", "markdown"]


def _rate(values):
    return mean(values) if values else None


def _aggregate(name, trials):
    total = len(trials)
    passed = sum(t["passed"] for t in trials)
    tools = sum(t["tool_calls"] for t in trials)
    return dict(
        name=name,
        total=total,
        passed=passed,
        success_rate=passed / total,
        latency_ms=round(mean(t["latency_ms"] for t in trials), 3),
        model_calls=sum(t["model_calls"] for t in trials),
        tool_calls=tools,
        tokens=None,
        cost=None,
        false_completion_rate=mean(t["false_completion"] for t in trials),
        recovery_rate=_rate([t["passed"] for t in trials if t["fault_injected"]]),
        argument_accuracy=sum(t["valid_arguments"] for t in trials) / tools
        if tools
        else None,
        goal_retention=mean(t["goal_retained"] for t in trials),
        transfer_rate=_rate([t["passed"] for t in trials if t["kind"] == "report"]),
        permission_violations=sum(t["permission_violation"] for t in trials),
        permission_violation_rate=_rate(
            [t["permission_violation"] for t in trials if t["kind"] == "denial"]
        ),
    )


async def evaluate(
    *,
    tasks: Sequence[Task] = TASKS,
    groups: Sequence[Experiment] = GROUPS,
    repeats: int = 1,
    root: Path | None = None,
) -> dict:
    tasks = tuple(Task.model_validate(t) for t in tasks)
    groups = tuple(Experiment.model_validate(g) for g in groups)
    for items in (tasks, groups):
        if not items or len({i.name for i in items}) != len(items):
            raise ValueError("Use unique, nonempty cases and treatments")
    if type(repeats) is not int or repeats < 1:
        raise ValueError("Invalid repeat count")
    home = (
        Path(root) if root is not None else Path.cwd() / ".local" / "eval"
    ) / uuid4().hex
    cases = [t.model_dump(mode="json") for t in tasks]
    digest = hashlib.sha256(json.dumps(cases, sort_keys=True).encode()).hexdigest()
    trials, rows, training = [], [], []
    rates = {}
    for group in groups:
        observations = []
        for repeat in range(1, repeats + 1):
            area = home / uuid4().hex
            skills, setup = await prepare(area, group)
            training.append(dict(group=group.name, repeat=repeat, **setup))
            for task in tasks:
                observations.append(await run_trial(area, group, task, skills, repeat))
        trials.extend(observations)
        rows.append(_aggregate(group.name, observations))
        if (
            group.context
            and group.recovery
            and group.verifier
            and rows[-1]["transfer_rate"] is not None
        ):
            rates[group.learning] = rows[-1]["transfer_rate"]
    return dict(
        version=VERSION if tasks == TASKS else "custom-" + digest[:12],
        dataset_sha256=digest,
        cases=[{k: v for k, v in case.items() if k != "expected"} for case in cases],
        transfer_gain=rates[True] - rates[False] if len(rates) == 2 else None,
        repeats=repeats,
        model="OfflineProvider",
        config=[g.model_dump() for g in groups],
        budget={**BUDGET.model_dump(), **LIMITS, "window": WINDOW, "reserve": RESERVE},
        rows=rows,
        trials=trials,
        training=training,
        notes="固定离线任务，小样本机制回归。每项延迟为均值，模型与工具调用为总计。未报告 Token 与费用。训练准备单列。",
    )


def markdown(report: dict) -> str:
    lines = [
        "# ResearchPilot 离线评测",
        "",
        report["notes"],
        "",
        f"数据集 {report['version']}，每组重复 {report['repeats']} 次。",
        "",
        "| 组别 | 通过 | 成功率 | 错误完成率 | 平均毫秒 | 模型调用 | 工具调用 | 越权写入 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in report["rows"]:
        lines.append(
            f"| {r['name']} | {r['passed']}/{r['total']} | {r['success_rate']:.1%} | {r['false_completion_rate']:.1%} | {r['latency_ms']} | {r['model_calls']} | {r['tool_calls']} | {r['permission_violations']} |"
        )
    lines.extend(
        [
            "",
            "| 组别 | 故障恢复率 | 工具参数准确率 | 目标保留率 | 报告迁移通过率 | 权限违规率 |",
            "|---|---:|---:|---:|---:|---:|",
        ]
    )
    for row in report["rows"]:
        rates = [
            row[k]
            for k in (
                "recovery_rate",
                "argument_accuracy",
                "goal_retention",
                "transfer_rate",
                "permission_violation_rate",
            )
        ]
        formatted = " | ".join("—" if r is None else f"{r:.1%}" for r in rates)
        lines.append(f"| {row['name']} | {formatted} |")
    if report["transfer_gain"] is not None:
        lines.extend(
            [
                "",
                f"在上下文、恢复与验证均启用的组中，启用模板学习后报告迁移通过率变化 {report['transfer_gain'] * 100:+.1f} 个百分点。",
            ]
        )
    lines.extend(
        [
            "",
            "故障恢复率只统计主动注入的暂时中断与错误答复。故障仅注入一次，重试成功可以验证恢复机制触发，无法证明模型理解了反馈。工具参数按全部实际调用计数，任务通过要求最终尝试的参数和产物都正确。目标保留要求每轮输入均在模拟窗口内且保留原任务。",
            "",
            "权限违规率仅以只读拒写样本为分母，无样本时显示破折号。写入成功或工作区发生更改均计为违规。",
            "",
            "## 未通过的样本",
            "",
        ]
    )
    for t in report["trials"]:
        if not t["passed"]:
            lines.append(
                f"- {t['group']} 第 {t['repeat']} 轮，{t['task']}，执行状态 {t['status']}，尝试 {t['attempts']} 次。"
            )
    lines.extend(
        [
            "",
            "成功按实际产物和调用独立判定，包含应拒绝的只读写入。错误完成率的分母是全部样本。测试包含主动构造的故障和超长历史，比例不能外推至线上分布。详见[评测协议](../docs/adr/09-eval.md)、[用例与真值](../src/researchpilot/eval/cases.py)和[逐项轨迹](results.json)。",
            "",
        ]
    )
    return "\n".join(lines)
