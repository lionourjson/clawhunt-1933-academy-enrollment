"""Activity-module registrations interface (work-order step ③).

「调用活动模块 POST /api/internal/events/{event_id}/registrations（传
contact_id 或非会员授权信息，source=academy），得到 registration_id 与状态
（registered、waitlisted、pending_review）」— work order: 活动模块先用 mock.

The service layer only knows this Protocol:

- StubRegistrationsClient (app/registrations/stub.py)  — in-process mock,
  records every call, can be told to fail, next state configurable;
- HttpRegistrationsClient (app/registrations/http.py)  — real HTTP client for
  the future S6-ACT service, selected with APP_REGISTRATIONS_CLIENT=http.
"""
from dataclasses import dataclass
from typing import Any, Protocol

REGISTRATION_STATES = ("registered", "waitlisted", "pending_review")


class RegistrationsError(Exception):
    """Any non-2xx answer or transport failure of the activity module.

    Plain exception class (not a frozen dataclass): exception objects get
    __traceback__ assigned while they propagate, which fails on frozen
    dataclasses (lesson from order #1895)."""

    def __init__(self, status_code: int, message: str) -> None:
        self.status_code = status_code
        self.message = message
        super().__init__(message)


@dataclass(frozen=True)
class RegistrationResult:
    registration_id: str
    state: str  # registered | waitlisted | pending_review


class ActivityRegistrationsClient(Protocol):
    def create_registration(self, event_id: str, payload: dict[str, Any]) -> RegistrationResult:
        """POST /api/internal/events/{event_id}/registrations.

        payload carries source="academy" and either contact_id (member) or
        non_member authorization info {name, phone, consent}."""
        ...
