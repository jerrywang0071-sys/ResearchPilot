from researchpilot.core.contracts import RunEvent


class EventCollector:
    def __init__(self):
        self._events: list[RunEvent] = []

    def emit(self, event: RunEvent) -> None:
        self._events.append(RunEvent.model_validate(event))

    def snapshot(self) -> tuple[RunEvent, ...]:
        return tuple(e.model_copy(deep=True) for e in self._events)
