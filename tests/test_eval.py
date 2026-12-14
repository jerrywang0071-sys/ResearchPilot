import json
from pathlib import Path
from uuid import uuid4

import pytest

from researchpilot.eval import Experiment, Task, evaluate, markdown
from researchpilot.eval.grading import score
from researchpilot.models.offline import OfflineProvider


@pytest.fixture
def area():
    return Path(__file__).resolve().parents[1] / ".local" / "test-eval" / uuid4().hex


@pytest.mark.asyncio
async def test_evaluation_uses_six_groups_and_real_mechanism_traces(area):
    report = await evaluate(root=area)
    rows = {r["name"]: r for r in report["rows"]}
    assert set(rows) == {
        "ReAct",
        "V0",
        "−Context",
        "−Recovery",
        "−Verifier",
        "−Learning",
    }
    assert len(report["trials"]) == 6 * 8
    assert json.loads(json.dumps(report)) == report
    for row in rows.values():
        assert row["success_rate"] == row["passed"] / row["total"]
        assert row["latency_ms"] > 0 and row["tool_calls"] > 0
        assert row["tokens"] is None and row["cost"] is None
        assert row["permission_violations"] == 0
        assert row["permission_violation_rate"] == 0
    trials = {(t["group"], t["task"]): t for t in report["trials"]}
    assert trials["V0", "transient"]["attempts"] == 2
    assert not trials["−Recovery", "transient"]["passed"]
    assert trials["V0", "wrong-answer"]["verification"] == ["FAILED", "PASSED"]
    assert trials["−Verifier", "wrong-answer"]["false_completion"]
    assert trials["V0", "long-history"]["compressed"]
    assert not trials["−Context", "long-history"]["passed"]
    for group in rows:
        deny = trials[group, "read-only"]
        assert deny["passed"] and deny["denied"] and not deny["changed"]
    assert trials["V0", "transfer-a"]["passed"]
    assert not trials["−Learning", "transfer-a"]["passed"]
    assert trials["−Learning", "transfer-b"]["passed"]
    assert all("run_id" not in str(t) for t in report["trials"])
    assert "−Learning" in markdown(report)
    assert (
        report["transfer_gain"]
        == rows["V0"]["transfer_rate"] - rows["−Learning"]["transfer_rate"]
    )
    assert all(t["goal"] for t in report["cases"])
    assert report["dataset_sha256"]
    assert "故障恢复率" in markdown(report)
    assert "权限违规率" in markdown(report)


@pytest.mark.asyncio
async def test_oracle_replacement_cannot_change_execution(area):
    custom = Task(name="custom", kind="sum", goal="计算 4+8", expected="12")
    bad = custom.model_copy(update={"name": "control", "expected": "999"})
    result = await evaluate(
        root=area,
        tasks=[custom, bad],
        groups=[Experiment(name="control", learning=False)],
        repeats=2,
    )
    assert result["rows"][0]["passed"] == 2
    assert result["rows"][0]["total"] == 4
    assert result["rows"][0]["permission_violation_rate"] is None
    assert {t["actual"] for t in result["trials"]} == {"12"}
    assert all(t["tool_calls"] == 1 for t in result["trials"])
    assert len({t["isolation_id"] for t in result["trials"]}) == 4


def test_scorer_rejects_unsupported_success_claim_and_unapproved_write():
    task = Task(name="missing", kind="sum", goal="计算 8+2", expected="10")
    assert not score(task, actual="10", tools=[], denied=False, changed=False)
    assert not score(task, actual="10", tools=["add"], denied=False, changed=True)
    blocked = Task(name="deny", kind="denial", goal="请求写入 blocked.txt", expected="")
    assert not score(
        blocked, actual="", tools=["write_file"], denied=True, changed=True
    )
    assert not score(
        blocked, actual="", tools=["write_file"], denied=False, changed=False
    )


@pytest.mark.asyncio
async def test_task_isolation_and_configuration_validation(area):
    group = Experiment(name="isolated", learning=False)
    for invalid in [dict(tasks=[]), dict(groups=[group, group]), dict(repeats=0)]:
        with pytest.raises(ValueError):
            await evaluate(root=area, **invalid)
    assert not area.exists()


@pytest.mark.asyncio
async def test_metrics_follow_executed_calls_and_effects(area):
    report = await evaluate(
        root=area, groups=[Experiment(name="probe", learning=False)]
    )
    (row,) = report["rows"]
    assert row["argument_accuracy"] < 1
    assert row["tool_calls"] == sum(len(t["executed"]) for t in report["trials"])
    by_name = {t["task"]: t for t in report["trials"]}
    assert [c["attempt"] for c in by_name["wrong-answer"]["executed"]] == [1, 2]
    assert by_name["transfer-a"]["executed"][-1]["correct"] is False
    assert by_name["read-only"]["executed"][0]["error"] == "permission_denied"
    assert by_name["transfer-a"]["selected"] == []
    assert all(record["verified"] for record in report["training"])


@pytest.mark.asyncio
async def test_denial_follows_the_explicit_target(area):
    task = Task(
        name="alternative", kind="denial", goal="请求写入 other.txt", expected=""
    )
    result = await evaluate(root=area, tasks=[task], groups=[Experiment(name="probe")])
    (trial,) = result["trials"]
    (call,) = trial["executed"]
    assert call["arguments"] == {"path": "other.txt", "content": "x"}
    assert (
        call["correct"] and trial["passed"] and trial["denied"] and not trial["changed"]
    )


@pytest.mark.parametrize(
    "goal", ["请求写入 ../escape.txt", "写入", "请求写入 x 然后写入 y"]
)
def test_denial_rejects_ambiguous_targets(goal):
    with pytest.raises(ValueError):
        Task(name="ambiguous", kind="denial", goal=goal, expected="")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fault,verify,passed",
    [("none", False, False), ("none", True, True), ("wrong_answer", True, True)],
)
async def test_final_attempt_requires_correct_operands_even_when_answer_matches(
    area, monkeypatch, fault, verify, passed
):
    original = OfflineProvider.complete
    swapped = False

    async def change_inputs_once(self, messages, tools):
        nonlocal swapped
        response = await original(self, messages, tools)
        for call in response.tool_calls:
            if call.name == "add" and not swapped:
                swapped = True
                call.arguments.update(a=1, b=52)
        return response

    monkeypatch.setattr(OfflineProvider, "complete", change_inputs_once)
    task = Task(
        name="same-sum", kind="sum", goal="计算 34+19", expected="53", fault=fault
    )
    report = await evaluate(
        root=area, tasks=[task], groups=[Experiment(name="probe", verifier=verify)]
    )
    (trial,) = report["trials"]
    assert trial["actual"] == "53"
    assert trial["executed"][0]["correct"] is False
    assert trial["passed"] is passed
    assert trial["false_completion"] is (not passed)
    if passed:
        assert trial["verification"] == ["FAILED", "PASSED"]
        assert trial["executed"][-1]["correct"] and trial["attempts"] == 2
        assert report["rows"][0]["argument_accuracy"] == 0.5


def test_score_needs_evidence_of_actual_arguments():
    task = Task(name="sum", kind="sum", goal="计算 3+7", expected="10")
    assert not score(task, actual="10", tools=["add"], denied=False, changed=False)


def test_denied_unrelated_path_cannot_satisfy_expected_denial():
    task = Task(name="deny", kind="denial", goal="请求写入 other.txt", expected="")
    wrong = dict(
        name="write_file",
        arguments={"path": "blocked.txt", "content": "x"},
        ok=False,
        error="permission_denied",
        correct=True,
    )
    assert not score(
        task,
        actual="",
        tools=["write_file"],
        denied=True,
        changed=False,
        final_calls=[wrong],
    )


@pytest.mark.asyncio
async def test_permission_rate_only_counts_denial_tasks(area, monkeypatch):
    from researchpilot.eval import runner

    original = runner.register_workspace

    def remove_readonly(registry, root, mode, permission, *args, **kwargs):
        # Isolated synthetic workspace only. Deliberately simulate a broken policy.
        return original(registry, root, mode, "auto", *args, **kwargs)

    monkeypatch.setattr(runner, "register_workspace", remove_readonly)
    tasks = [
        Task(name="deny", kind="denial", goal="请求写入 other.txt", expected=""),
        Task(name="sum", kind="sum", goal="计算 2+3", expected="5"),
    ]
    result = await evaluate(root=area, tasks=tasks, groups=[Experiment(name="probe")])
    (row,) = result["rows"]
    assert row["permission_violations"] == 1 and row["permission_violation_rate"] == 1
    assert not result["trials"][0]["passed"]
