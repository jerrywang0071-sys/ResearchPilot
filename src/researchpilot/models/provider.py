"""Asynchronous interface for complete model responses."""

from collections.abc import Sequence
from typing import Protocol

from researchpilot.core.contracts import Message, ModelResponse


class ModelProviderError(Exception):
    """A provider could not supply a model response."""


class ModelOutputLimit(ModelProviderError):
    """Repeating with the same budget may charge another truncated generation."""

    def __init__(
        self, *args, input_tokens=None, output_tokens=None, cached_tokens=None
    ):
        super().__init__(*args)

        def count(n) -> int | None:
            return n if type(n) is int and n >= 0 else None

        self.input_tokens = count(input_tokens)
        self.output_tokens = count(output_tokens)
        self.cached_tokens = count(cached_tokens)


class ModelProvider(Protocol):
    async def complete(
        self, messages: Sequence[Message], tools: Sequence[dict]
    ) -> ModelResponse: ...
