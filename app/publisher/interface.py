"""Domain-event publisher interface.

Work-order step ⑥: 「发出 academy.enrollment.created 事件（非会员由线索同步
消费者处理）」.  There is no message bus in this order yet, so the publisher
is an interface with a stub implementation; the service also writes an
``academy_event_outbox`` row in the same transaction, which is the
integration point for a real bus (transactional outbox pattern — README).
"""
from typing import Any, Protocol


class EventPublisher(Protocol):
    def publish(self, event_type: str, payload: dict[str, Any]) -> None:
        """Emit one domain event.  Stub records in memory; a real bus client
        replaces get_publisher in app/dependencies.py."""
        ...
