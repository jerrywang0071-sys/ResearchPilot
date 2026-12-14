"""Validated data exchanged by models, tools and the local runtime."""

from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    FiniteFloat,
    NonNegativeInt,
    SecretStr,
    field_validator,
    model_validator,
)


def _require_float(value: object) -> float:
    if type(value) is not float:
        raise ValueError("Expected a built-in float")
    return value


def _require_utf8(value: str) -> str:
    value.encode("utf-8")
    return value


_Text = Annotated[str, AfterValidator(_require_utf8)]
_NonBlank = Annotated[_Text, Field(pattern=r"\S")]
_JsonFloat = Annotated[FiniteFloat, BeforeValidator(_require_float)]
type JsonValue = (
    _Text | int | _JsonFloat | bool | None | list[JsonValue] | dict[_Text, JsonValue]
)


class _Contract(BaseModel):
    model_config = ConfigDict(
        strict=True, extra="forbid", frozen=True, revalidate_instances="always"
    )


class ToolCall(_Contract):
    id: _NonBlank
    name: _NonBlank
    arguments: dict[_Text, JsonValue]
    # Opaque round-trip data only. Never include in history, events or repr.
    google_signature: _NonBlank | None = Field(default=None, exclude=True, repr=False)
    deepseek_replay: SecretStr | None = Field(default=None, exclude=True, repr=False)
    anthropic_replay: SecretStr | None = Field(default=None, exclude=True, repr=False)
    # Bind compatible providers' opaque tool metadata to its source.
    compatible_replay: tuple[Literal["kimi", "glm"], SecretStr] | None = Field(
        default=None, exclude=True, repr=False
    )


class ToolResult(_Contract):
    call_id: _NonBlank
    ok: bool
    output: JsonValue = None
    error: _NonBlank | None = None

    @model_validator(mode="after")
    def check_outcome(self) -> Self:
        if self.ok and self.error is not None:
            raise ValueError("A successful tool result cannot include an error")
        if not self.ok and (self.error is None or self.output is not None):
            raise ValueError("A failed tool result requires an error and no output")
        return self


class Message(_Contract):
    role: Literal["system", "user", "assistant", "tool"]
    content: _Text
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_call_id: _NonBlank | None = None

    @model_validator(mode="after")
    def check_tool_call_id(self) -> Self:
        if self.role == "tool" and self.tool_call_id is None:
            raise ValueError("A tool message requires a tool_call_id")
        return self


class ModelResponse(_Contract):
    content: _Text
    tool_calls: list[ToolCall] = Field(default_factory=list)
    input_tokens: NonNegativeInt | None = None
    output_tokens: NonNegativeInt | None = None
    cached_tokens: NonNegativeInt | None = None

    @property
    def finish_reason(self) -> Literal["stop", "tool_calls"]:
        return "tool_calls" if self.tool_calls else "stop"


class RunEvent(_Contract):
    run_id: _NonBlank
    seq: NonNegativeInt
    kind: _NonBlank
    data: dict[_Text, JsonValue] = Field(default_factory=dict)


class RunResult(_Contract):
    status: Literal["completed", "failed", "budget_exhausted"]
    answer: _Text
    verified: bool = False
    model_calls: NonNegativeInt
    tool_calls: NonNegativeInt

    @field_validator("verified")
    @classmethod
    def require_unverified(cls, value: bool) -> bool:
        if value:
            raise ValueError("Independent verification is unavailable in stage 01")
        return value
