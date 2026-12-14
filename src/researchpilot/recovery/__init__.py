"""Per-task recovery decisions. Only the authorized caller executes a decision."""

from researchpilot.models.provider import ModelProviderError
from researchpilot.tools.dispatcher import ToolError


class BudgetManager:
    def __init__(self, *, max_attempts=2, max_retries=1, max_reviews=2):
        self._remaining = {
            "attempt": max_attempts,
            "retry": max_retries,
            "review": max_reviews,
        }
        if any(type(n) is not int or n < 0 for n in self._remaining.values()):
            raise ValueError("Budgets must be nonnegative integers")

    def remaining(self, kind: str) -> int:
        return self._remaining[kind]

    def consume(self, kind: str) -> bool:
        if self.remaining(kind) == 0:
            return False
        self._remaining[kind] -= 1
        return True


class ErrorClassifier:
    @staticmethod
    def classify(error: str | Exception) -> str:
        if isinstance(error, (TimeoutError, ConnectionError, ModelProviderError)):
            return "transient"
        if isinstance(error, PermissionError):
            return "permission"
        if isinstance(error, ToolError):
            error = error.code
        match error:
            case "timeout" | "model_error" | "connection_error":
                return "transient"
            case "permission_denied" | "unsafe_path" | "unknown_effect":
                return "permission"
            case "invalid_arguments" | "verification_failed":
                return "correctable"
            case "unknown_tool" | "backend_unavailable":
                return "unavailable"
            case "verification_inconclusive":
                return "missing_evidence"
            case _:
                return "unclassified"


class RetryPolicy:
    @staticmethod
    def action(category: str) -> str:
        return {
            "transient": "retry",
            "permission": "manual",
            "correctable": "correct",
            "unavailable": "alternate",
            "missing_evidence": "replan",
        }.get(category, "stop")


class LoopDetector:
    def __init__(self):
        self._seen = set()

    def repeated(self, category: str, progress: str) -> bool:
        key = (category, progress)
        if key in self._seen:
            return True
        self._seen.add(key)
        return False


class RecoveryManager:
    def __init__(self, *, max_attempts=2, max_retries=1, max_reviews=2):
        self.budget = BudgetManager(
            max_attempts=max_attempts, max_retries=max_retries, max_reviews=max_reviews
        )
        self._loops = LoopDetector()

    def decide(
        self,
        error: str | Exception,
        *,
        retry_safe: bool = False,
        authorized: bool = True,
        unknown_effect: bool = False,
        progress: str = "",
    ) -> dict:
        category = ErrorClassifier.classify(error)
        if (
            unknown_effect is not False
            or retry_safe is not True
            or authorized is not True
        ):
            return {"action": "manual", "reason": "unsafe_to_replay"}
        action = RetryPolicy.action(category)
        if action in ("stop", "manual"):
            return {"action": action, "reason": category}
        if not self.budget.remaining("attempt") or (
            category in ("correctable", "missing_evidence")
            and not self.budget.remaining("review")
        ):
            return {"action": "stop", "reason": "budget_exhausted"}
        if self._loops.repeated(category, progress):
            return {"action": "stop", "reason": "loop_detected"}
        if not self.budget.consume("retry"):
            return {"action": "stop", "reason": "budget_exhausted"}
        return {"action": action, "reason": category}
