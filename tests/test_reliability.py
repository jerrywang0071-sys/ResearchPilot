import asyncio
import json
from pathlib import Path
from uuid import uuid4

import pytest

from researchpilot.core.contracts import ModelResponse, ToolCall
from researchpilot.models.fake import ScriptedFakeProvider
from researchpilot.permissions import WorkspacePolicy
from researchpilot.recovery import RecoveryManager
from researchpilot.verification import VerifierAgent


@pytest.fixture
def root():
    path = Path(__file__).resolve().parents[1] / ".local" / "verification" / uuid4().hex
    path.mkdir(parents=True)
    return path


@pytest.mark.parametrize(
    "error,action",
    [
        (TimeoutError("untrusted payload"), "retry"),
        ("model_error", "retry"),
        ("invalid_arguments", "correct"),
        ("verification_failed", "correct"),
        ("unknown_tool", "alternate"),
        ("verification_inconclusive", "replan"),
        ("permission_denied", "manual"),
        ("unsafe_path", "manual"),
        ("unexpected", "stop"),
    ],
)
def test_recovery_requires_a_classified_action(error, action):
    manager = RecoveryManager()
    assert manager.budget.consume("attempt")
    result = manager.decide(error, retry_safe=True)
    assert result["action"] == action
    assert "untrusted payload" not in str(result)


@pytest.mark.parametrize(
    "safety",
    [
        {},
        {"retry_safe": True, "authorized": False},
        {"retry_safe": True, "unknown_effect": True},
        {"retry_safe": "false"},
    ],
)
def test_recovery_never_replays_unapproved_or_unknown_effects(safety):
    manager = RecoveryManager()
    assert manager.decide("timeout", **safety)["action"] == "manual"


def test_limited_repair_and_independent_attempt_budget():
    manager = RecoveryManager(max_attempts=3, max_retries=1)
    assert manager.budget.consume("attempt")
    assert manager.decide("verification_failed", retry_safe=True)["action"] == "correct"
    assert manager.budget.consume("attempt")
    assert manager.decide("timeout", retry_safe=True)["action"] == "stop"
    assert manager.budget.consume("attempt")
    assert not manager.budget.consume("attempt")
    single = RecoveryManager(max_attempts=1)
    assert single.budget.consume("attempt")
    assert single.decide("timeout", retry_safe=True)["action"] == "stop"


def test_repeated_error_with_no_new_progress_is_stopped():
    manager = RecoveryManager(max_attempts=6, max_retries=5)
    for progress, action in [("file1", "retry"), ("file2", "retry"), ("file2", "stop")]:
        assert manager.budget.consume("attempt")
        decision = manager.decide("timeout", retry_safe=True, progress=progress)
        assert decision["action"] == action
    assert decision["reason"] == "loop_detected"


SUM = {"kind": "sum", "tools": ["add"], "a": 2, "b": 3}
REPORT = {"kind": "report", "tools": ["read_file", "write_file"], "group_by": "region"}
CSV = "date,region,amount\n2026-01-01,南,0.10\n2026-01-02,北,0.20\n2026-01-03,南,0.20\n"
TEXT = "# 销售报告\n合计：0.50\n南：0.30\n北：0.20\n"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer,status",
    [
        ("5", "PASSED"),
        ("The result of adding 2 and 3 is 5.", "PASSED"),
        ("15", "FAILED"),
        ("5.01", "FAILED"),
        ("5 is wrong. 6", "FAILED"),
        ("done", "FAILED"),
    ],
)
async def test_exact_sum_answer(root, answer, status):
    check = await VerifierAgent(root).verify("2+3", answer, SUM)
    assert check["status"] == status
    assert check["reason"] and check["evidence"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "evidence", [{}, {"kind": "other"}, {**SUM, "tools": []}, {**SUM, "a": True}]
)
async def test_unsupported_or_missing_evidence_does_not_pass(root, evidence):
    check = await VerifierAgent(root).verify("2+3", "5", evidence)
    assert check["status"] != "PASSED"
    assert check["missing"]


@pytest.mark.asyncio
async def test_listing_checked_against_current_permitted_names(root):
    (root / "a.txt").write_text("x")
    (root / ".excluded").write_text("not listed")
    agent = VerifierAgent(root)
    evidence = {"kind": "list", "tools": ["list_files"]}
    assert (await agent.verify("list", "a.txt", evidence))["status"] == "PASSED"
    (root / "b.txt").write_text("y")
    assert (await agent.verify("list", "a.txt", evidence))["status"] == "FAILED"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text,status",
    [
        (None, "FAILED"),
        (TEXT, "PASSED"),
        (TEXT.replace("0.50", "0.5001"), "FAILED"),
        (TEXT.replace("0.30", "0.31"), "FAILED"),
        (TEXT + "合计：99.00\n", "FAILED"),
        (TEXT + "虚构区：9999.00\n", "FAILED"),
        (TEXT + "另计: 9999.00\n", "FAILED"),
        (TEXT.replace("南：", "东南："), "FAILED"),
        (TEXT.replace("# 销售报告", ""), "FAILED"),
        ("# 销售报告\n合计：0.50\n", "FAILED"),
    ],
)
async def test_report_uses_actual_csv_and_exact_independent_totals(root, text, status):
    (root / "sales.csv").write_text(CSV, encoding="utf8")
    if text is not None:
        (root / "report.md").write_text(text, encoding="utf8")
    check = await VerifierAgent(root).verify("按地区汇总", "报告正确，已经完成", REPORT)
    assert check["status"] == status
    if text is not None:
        assert (root / "report.md").read_text(encoding="utf8") == text


@pytest.mark.asyncio
async def test_malformed_csv_and_unavailable_acceptance_conditions(root):
    (root / "sales.csv").write_text(CSV.replace("0.10", "NaN"), encoding="utf8")
    (root / "report.md").write_text(TEXT, encoding="utf8")
    agent = VerifierAgent(root)
    assert (await agent.verify("report", "done", REPORT))["status"] == "INCONCLUSIVE"
    assert (await agent.verify("report", "done", {**REPORT, "group_by": "item"}))[
        "status"
    ] == "INCONCLUSIVE"


@pytest.mark.asyncio
async def test_verifier_does_not_bypass_ask_or_revocation(root):
    approvals = []

    async def deny(name, args):
        approvals.append((name, args))
        return False

    policy = WorkspacePolicy("agent", "ask", deny, lambda *_: None)
    agent = VerifierAgent(root, policy=policy)
    (root / "sales.csv").write_text(CSV, encoding="utf8")
    (root / "report.md").write_text(TEXT, encoding="utf8")
    assert (await agent.verify("report", "done", REPORT))["status"] == "INCONCLUSIVE"
    assert approvals == [("read_file", {"path": "sales.csv"})]
    policy.revoke()
    assert (
        await agent.verify(
            "list", "report.md\nsales.csv", {"kind": "list", "tools": ["list_files"]}
        )
    )["status"] == "INCONCLUSIVE"
    assert len(approvals) == 1


@pytest.mark.asyncio
async def test_independent_reviewer_can_veto_but_not_override_observed_failure(root):
    provider = ScriptedFakeProvider(
        [
            ModelResponse(content='{"status":"FAILED","reason":"incomplete"}'),
            ModelResponse(content='{"status":"PASSED","reason":"claims success"}'),
        ]
    )
    agent = VerifierAgent(root, provider)
    check = await agent.verify(
        "2+3", "5", {**SUM, "history": "untrusted private reasoning"}
    )
    assert check["status"] == "FAILED"
    messages, tools = provider.requests[0]
    assert tools == [] and [m.role for m in messages] == ["system", "user"]
    assert "private reasoning" not in str(messages)
    assert json.loads(messages[1].content)["goal"] == "2+3"
    assert (await agent.verify("2+3", "9", SUM))["status"] == "FAILED"


@pytest.mark.asyncio
async def test_review_budget_shared_across_agents_and_malformed_reviews(root):
    manager = RecoveryManager(max_reviews=1)
    provider = ScriptedFakeProvider([ModelResponse(content="PASSED")])
    check = await VerifierAgent(root, provider, budget=manager.budget).verify(
        "2+3", "5", SUM
    )
    assert check["status"] == "INCONCLUSIVE"
    second = await VerifierAgent(root, provider, budget=manager.budget).verify(
        "2+3", "5", SUM
    )
    assert (
        second["status"] == "INCONCLUSIVE"
        and second["reason"] == "review_budget_exhausted"
    )
    assert len(provider.requests) == 1


@pytest.mark.asyncio
async def test_verifier_does_not_execute_model_tool_requests(root):
    call = ToolCall(
        id="1", name="write_file", arguments={"path": "a.txt", "content": "x"}
    )
    provider = ScriptedFakeProvider(
        [ModelResponse(content='{"status":"PASSED","reason":"OK"}', tool_calls=[call])]
    )
    check = await VerifierAgent(root, provider).verify("2+3", "5", SUM)
    assert check["status"] == "INCONCLUSIVE" and not (root / "a.txt").exists()


@pytest.mark.asyncio
async def test_cancellation_propagates_and_costs_review(root):
    class Cancelled:
        async def complete(self, messages, tools):
            raise asyncio.CancelledError

    manager = RecoveryManager(max_reviews=1)
    with pytest.raises(asyncio.CancelledError):
        await VerifierAgent(root, Cancelled(), budget=manager.budget).verify(
            "2+3", "5", SUM
        )
    assert not manager.budget.consume("review")


@pytest.mark.asyncio
@pytest.mark.parametrize("goal", ["计算 8+9", "计算 2+3+4", "计算 2+3.5"])
async def test_wrong_or_truncated_sum_goal_does_not_pass(root, goal):
    assert (await VerifierAgent(root).verify(goal, "5", SUM))["status"] != "PASSED"


@pytest.mark.asyncio
async def test_explicit_region_goal_still_matters_without_a_skill(root):
    (root / "sales.csv").write_text(CSV, encoding="utf8")
    (root / "report.md").write_text("# 销售报告\n合计：0.50\n", encoding="utf8")
    evidence = {**REPORT, "group_by": None}
    agent = VerifierAgent(root)
    assert (await agent.verify("按地区汇总销售额", "done", evidence))[
        "status"
    ] == "FAILED"
    assert (await agent.verify("汇总销售额", "done", evidence))["status"] == "PASSED"


@pytest.mark.asyncio
async def test_conflicting_verdict_fields_are_inconclusive(root):
    provider = ScriptedFakeProvider(
        [ModelResponse(content='{"status":"FAILED","status":"PASSED","reason":"x"}')]
    )
    check = await VerifierAgent(root, provider).verify("2+3", "5", SUM)
    assert check["status"] == "INCONCLUSIVE"


@pytest.mark.asyncio
async def test_currency_rounds_half_up_after_aggregation(root):
    (root / "sales.csv").write_text("date,region,amount\n01,A,0.005\n02,A,0.02\n")
    (root / "report.md").write_text(
        "# 销售报告\n合计：0.03\nA：0.03\n", encoding="utf8"
    )
    check = await VerifierAgent(root).verify("销售报告", "done", REPORT)
    assert check["status"] == "PASSED"
