"""In-memory event publisher stub: records every published event so tests can
assert the enrollment flow emitted ``academy.enrollment.created`` exactly once
with the expected payload."""
from typing import Any


class StubEventPublisher:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def publish(self, event_type: str, payload: dict[str, Any]) -> None:
        self.events.append({"event_type": event_type, "payload": dict(payload)})

    def reset(self) -> None:
        self.events.clear()
