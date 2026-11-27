"""HTTP client for the real activity-module registrations endpoint
(S6-ACT service).  Selected with APP_REGISTRATIONS_CLIENT=http; the stub
stays the default (work order: 活动模块先用 mock).

POST {APP_REGISTRATIONS_BASE_URL}/api/internal/events/{event_id}/registrations
expects 200/201 with {"registration_id": str, "state": "registered"|
"waitlisted"|"pending_review"}; any non-2xx answer or transport failure maps
to RegistrationsError (the service layer compensates the step-② deduction).
"""
import httpx

from app.registrations.interface import (
    REGISTRATION_STATES,
    RegistrationResult,
    RegistrationsError,
)


class HttpRegistrationsClient:
    def __init__(self, base_url: str, timeout_seconds: float = 5.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds

    def create_registration(self, event_id: str, payload: dict) -> RegistrationResult:
        url = f"{self.base_url}/api/internal/events/{event_id}/registrations"
        try:
            response = httpx.post(url, json=payload, timeout=self.timeout_seconds)
        except httpx.HTTPError as exc:
            raise RegistrationsError(status_code=0, message=f"transport failure: {exc}") from exc
        if response.status_code < 200 or response.status_code >= 300:
            raise RegistrationsError(
                status_code=response.status_code,
                message=f"activity module returned {response.status_code}",
            )
        try:
            body = response.json()
        except ValueError as exc:
            raise RegistrationsError(status_code=response.status_code,
                                     message="activity module returned non-JSON") from exc
        registration_id = body.get("registration_id")
        state = body.get("state")
        if not registration_id or state not in REGISTRATION_STATES:
            raise RegistrationsError(
                status_code=response.status_code,
                message="activity module answer missing registration_id or state",
            )
        return RegistrationResult(registration_id=str(registration_id), state=state)
