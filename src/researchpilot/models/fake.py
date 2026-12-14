"""Deterministic in-memory provider for offline runs."""

from collections import deque
from collections.abc import Sequence

from pydantic import TypeAdapter

from researchpilot.core.contracts import JsonValue, Message, ModelResponse, _Text
from researchpilot.models.provider import ModelProviderError

_TOOL_SCHEMAS = TypeAdapter(list[dict[_Text, JsonValue]])


class ScriptedFakeProvider:
    def __init__(self, responses: Sequence[ModelResponse]) -> None:
        self._responses = deque(ModelResponse.model_validate(r) for r in responses)
        self.requests: list[tuple[list[Message], list[dict]]] = []

    async def complete(
        self, messages: Sequence[Message], tools: Sequence[dict]
    ) -> ModelResponse:
        # Validation rebuilds the mutable containers inside frozen contracts.
        history = [Message.model_validate(message) for message in messages]
        schemas = _TOOL_SCHEMAS.validate_python(list(tools), strict=True)
        self.requests.append((history, schemas))
        if not self._responses:
            raise ModelProviderError("Scripted responses exhausted")
        return self._responses.popleft()
