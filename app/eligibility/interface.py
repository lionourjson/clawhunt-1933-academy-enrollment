"""Signup-eligibility service interface (work-order step ①).

「调用报名资格校验服务」— the eligibility service is owned by another work
order (the mini-program course-detail / signup-state service, S3-MINI side).
This order therefore mocks it first (统一技术约定: 依赖其他工单的接口时，用
接口桩或 mock 先行，并在 README 写明对接点).

The service layer only knows this Protocol:

- StubSignupEligibilityClient (app/eligibility/stub.py) — in-process mock;
  tests/smkoke configure per-session signup info, lookups are recorded.

Eligibility states (open set — the owning order defines the full list; the
states below are the ones this order's stub speaks):

- can_signup            normal enrollment path (step ② may deduct)
- waitlist_available    session full, waitlist has room -> waitlist enrollment
                        (no deduction at enrollment; deduction on promotion)
- closed / not_started / ended / already_signed_up / not_member / full ...
                        NOT enrollable -> 409 with signup_state (AC4: closed)
"""
from dataclasses import dataclass
from typing import Protocol


class SessionNotFoundError(Exception):
    """The eligibility service does not know this session (unknown sid -> 404)."""


@dataclass(frozen=True)
class SessionSignupInfo:
    """Everything step ① tells this order about one course session."""

    session_id: str
    course_id: str | None
    event_id: str            # the activity-module event the session synced to
    signup_state: str        # can_signup | waitlist_available | closed | ...
    fee_mode: str            # entitlement deducts 1 slot; other values do not
    audience: str            # member_only | public | invite_only


class SignupEligibilityClient(Protocol):
    def get_signup_info(self, session_id: str) -> SessionSignupInfo:
        """Return the signup snapshot for one course session.

        Raises SessionNotFoundError for an unknown session."""
        ...
