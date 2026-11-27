"""In-process mock of the activity module's registrations endpoint (the
work-order mock: 活动模块先用 mock).

Behaviour:
- create_registration returns RegistrationResult(registration_id="reg-<n>",
  state=<resolved state>);
- state resolution: ``state_by_event`` first (a demo activity module knows a
  full session's event lands on its waitlist — evt-a002 -> waitlisted,
  evt-a004 -> pending_review; FICTIONAL demo events), falling back to
  ``next_state`` (tests drive any state explicitly);
- every call is appended to ``calls`` with the full payload so tests can
  assert exactly what was sent (source=academy, contact_id / non_member);
- ``fail_with`` injects the next failure (AC1: the mock returns a failure so
  the deduction of step ② must be refunded);
- unknown states raise RegistrationsError (a real module would never answer
  an undocumented state — fail closed).
"""
from typing import Any

from app.registrations.interface import REGISTRATION_STATES, RegistrationResult, RegistrationsError

# FICTIONAL demo mapping: the seeded eligibility sessions pair evt-a002 with a
# full session (waitlist_available) and evt-a004 with a review session.
DEMO_STATE_BY_EVENT = {"evt-a002": "waitlisted", "evt-a004": "pending_review"}


class StubRegistrationsClient:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self._fail_with: int | None = None
        self.next_state: str = "registered"
        self.state_by_event: dict[str, str] = dict(DEMO_STATE_BY_EVENT)
        self._seq = 0

    # --- test controls ------------------------------------------------------
    def fail_with(self, status_code: int) -> None:
        """Make the next client call fail with this HTTP status."""
        self._fail_with = status_code

    def reset(self) -> None:
        self.calls.clear()
        self._fail_with = None
        self.next_state = "registered"
        self.state_by_event = dict(DEMO_STATE_BY_EVENT)
        self._seq = 0

    # --- ActivityRegistrationsClient -----------------------------------------
    def create_registration(self, event_id: str, payload: dict[str, Any]) -> RegistrationResult:
        if self._fail_with is not None:
            status = self._fail_with
            self._fail_with = None
            self.calls.append({"event_id": event_id, "payload": dict(payload),
                               "failed_with": status})
            raise RegistrationsError(
                status_code=status, message=f"activity module returned {status}"
            )
        state = self.state_by_event.get(event_id, self.next_state)
        if state not in REGISTRATION_STATES:
            raise RegistrationsError(
                status_code=500, message=f"stub misconfigured: unknown state {state}"
            )
        self._seq += 1
        registration_id = f"reg-{self._seq:04d}"
        self.calls.append({
            "event_id": event_id,
            "payload": dict(payload),
            "registration_id": registration_id,
            "state": state,
        })
        return RegistrationResult(registration_id=registration_id, state=state)
