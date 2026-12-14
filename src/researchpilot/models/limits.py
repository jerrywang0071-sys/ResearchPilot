"""User-controlled token budgets. Provider limits and our defaults are distinct."""

from dataclasses import asdict, dataclass
from hashlib import sha256
import re

from researchpilot.models.effort import use_responses


def identity(profile):
    # Two local protocols can point at exactly the same weights.
    value = profile["base_url"].rstrip("/").lower() + "\n" + profile["model"].lower()
    return sha256(value.encode()).hexdigest()[:24]


@dataclass(frozen=True)
class Limits:
    recommended_context: int = 32768
    recommended_output: int = 4096
    min_output: int = 1
    max_output: int | None = None
    max_input: int | None = None

    def describe(self, overrides):
        return asdict(self) | {
            "context_window": overrides.get("context_window"),
            "max_tokens": overrides.get("max_tokens"),
        }

    def resolve(self, overrides):
        window = overrides.get("context_window") or self.recommended_context
        output = overrides.get("max_tokens") or self.recommended_output
        if output < self.min_output or (self.max_output and output > self.max_output):
            raise ValueError(
                f"单次输出上限最低为 {self.min_output} tokens。"
                + (f"最高为 {self.max_output} tokens。" if self.max_output else "")
            )
        if output >= window:
            raise ValueError("单次输出上限必须小于上下文窗口，请为输入留出空间。")
        return window, output


# Documented bounds for the first-party endpoints, with conservative output
# recommendations. Never infer the limits of a gateway from its model alias.
KNOWN = {
    "deepseek": {
        k: Limits(1048576, 32768, 1, 393216)
        for k in ("deepseek-flash", "deepseek-v4-flash", "deepseek-v4-pro")
    },
    "gpt": {
        "gpt-6.3-astra": Limits(1050000, 32768, 16, 128000, 922000),
        "gpt-5.5": Limits(1050000, 32768, 1, 128000),
        "gpt-5.4-mini": Limits(400000, 32768, 1, 128000),
        "gpt-5-mini": Limits(400000, 32768, 1, 128000),
    },
    "gemini": {
        k: Limits(1048576, 32768, 1, 65536)
        for k in (
            "gemini-4-neon",
            "gemini-4-hydrogen",
            "gemini-4-carbon",
            "gemini-3.8-flash",
        )
    },
    "claude": {
        k: Limits(1_000_000, 32768, 1, 128_000)
        for k in (
            "claude-sonnet-5-5",
            "claude-opus-5-5",
            "claude-haiku-5-5",
            "claude-fable-5-2",
            "claude-opus-4-6",
        )
    }
    | {"claude-sonnet-4-6": Limits(1_000_000, 32768, 1, 64_000)},
    "kimi": {
        k: Limits(1_000_000, 32768)
        for k in ("kimi-k3.1-pro", "kimi-k3.1-pro-highspeed", "kimi-k3")
    }
    | {
        k: Limits(262144, 32768)
        for k in (
            "kimi-k2.7-code",
            "kimi-k2.7-code-highspeed",
            "kimi-k2.6",
            "kimi-k2.5",
        )
    },
    "glm": {
        k: Limits(1_000_000, 32768, 1, 128_000)
        for k in ("glm-5.4", "glm-5.3", "glm-5.3-flash", "glm-5.3-flashx", "glm-5.2")
    }
    | {
        k: Limits(200_000, 32768, 1, 128_000)
        for k in ("glm-4.7", "glm-4.7-flash", "glm-4.7-flashx", "glm-5", "glm-5.1")
    },
}


def recommendations(provider, model):
    normalized = re.sub(r"-\d{4}-\d{2}-\d{2}$", "", model.lower())
    return KNOWN.get(provider, {}).get(normalized) or Limits(
        min_output=16 if use_responses(provider, normalized) else 1
    )


def request_timeout(output):
    # A large non-streaming result can legitimately take minutes to return.
    return min(14400, max(120, output // 25))
