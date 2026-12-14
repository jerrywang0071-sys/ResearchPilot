"""In-memory catalog of trusted, application-provided tools."""

from collections.abc import Awaitable, Callable
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.dataclasses import dataclass
from pydantic.json_schema import GenerateJsonSchema

from researchpilot.core.contracts import JsonValue


@dataclass(frozen=True, config=ConfigDict(strict=True, extra="forbid"))
class ToolSpec:
    name: Annotated[str, Field(pattern=r"\S")]
    description: Annotated[str, Field(pattern=r"\S")]
    args_model: type[BaseModel]
    handler: Callable[..., Awaitable[JsonValue]]
    backend: str = "pure"
    risk: Literal["low", "medium", "high"] = "low"
    side_effects: bool = False
    parallel_safe: bool = False
    retry_safe: bool = False


class _ArgumentSchema(GenerateJsonSchema):
    def model_schema(self, schema):
        result = super().model_schema(schema)
        if not schema.get("root_model"):
            result["additionalProperties"] = False
        return result


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._tools:
            raise ValueError("Tool name already registered")
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def schemas(self) -> list[dict]:
        schemas = []
        for spec in self._tools.values():
            parameters = spec.args_model.model_json_schema(
                schema_generator=_ArgumentSchema
            )
            schemas.append(
                {
                    "name": spec.name,
                    "description": spec.description,
                    "parameters": parameters,
                }
            )
        return schemas
