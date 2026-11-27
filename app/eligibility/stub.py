"""In-process mock of the signup-eligibility service (work-order step ① mock).

Behaviour:
- ``sessions`` maps session_id (str) -> SessionSignupInfo; unknown ids raise
  SessionNotFoundError (-> 404);
- every lookup is appended to ``calls`` so tests can assert the service was
  consulted exactly once per request;
- ``set_session`` registers a session snapshot (tests override freely);
- the constructor seeds FICTIONAL demo sessions (ids 7f0a3d1e-…-…0a1 …0a5)
  so the smoke run works out of the box — all names/ids are invented.
"""
from app.eligibility.interface import SessionNotFoundError, SessionSignupInfo

DEMO_SESSIONS = (
    SessionSignupInfo(
        session_id="7f0a3d1e-2222-4c2a-9a01-0000000000a1",
        course_id="3c2b1a0e-5555-4d3e-8a01-0000000000c1",
        event_id="evt-a001", signup_state="can_signup",
        fee_mode="entitlement", audience="public"),
    SessionSignupInfo(
        session_id="7f0a3d1e-2222-4c2a-9a01-0000000000a2",
        course_id="3c2b1a0e-5555-4d3e-8a01-0000000000c1",
        event_id="evt-a002", signup_state="waitlist_available",
        fee_mode="entitlement", audience="member_only"),
    SessionSignupInfo(
        session_id="7f0a3d1e-2222-4c2a-9a01-0000000000a3",
        course_id=None,
        event_id="evt-a001", signup_state="closed",
        fee_mode="entitlement", audience="public"),
    SessionSignupInfo(
        session_id="7f0a3d1e-2222-4c2a-9a01-0000000000a4",
        course_id=None,
        event_id="evt-a004", signup_state="can_signup",
        fee_mode="entitlement", audience="member_only"),
    SessionSignupInfo(
        session_id="7f0a3d1e-2222-4c2a-9a01-0000000000a5",
        course_id=None,
        event_id="evt-a005", signup_state="can_signup",
        fee_mode="none", audience="public"),
)


class StubSignupEligibilityClient:
    def __init__(self) -> None:
        self.sessions: dict[str, SessionSignupInfo] = {
            s.session_id: s for s in DEMO_SESSIONS
        }
        self.calls: list[str] = []

    # --- test controls ------------------------------------------------------
    def set_session(self, info: SessionSignupInfo) -> None:
        self.sessions[info.session_id] = info

    def reset(self) -> None:
        self.sessions.clear()
        self.calls.clear()

    # --- SignupEligibilityClient --------------------------------------------
    def get_signup_info(self, session_id: str) -> SessionSignupInfo:
        self.calls.append(session_id)
        info = self.sessions.get(session_id)
        if info is None:
            raise SessionNotFoundError(f"unknown session {session_id}")
        return info
