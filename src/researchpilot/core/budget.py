from pydantic import BaseModel, ConfigDict, NonNegativeInt


class RunBudget(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")
    max_model_calls: NonNegativeInt | None = 8
    max_tool_calls: NonNegativeInt | None = 16
