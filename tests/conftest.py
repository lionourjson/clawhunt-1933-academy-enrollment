"""pytest fixtures: real PostgreSQL 16 (never SQLite).

- test database APP_DATABASE_TEST_URL (default
  postgresql+psycopg://postgres@127.0.0.1:5432/academy_enrollments_test) is
  created via APP_DATABASE_ADMIN_URL when missing;
- each test runs inside a transaction that is rolled back afterwards;
- dependency_overrides swap get_db/get_session for the test session and bind
  fresh stubs (eligibility / entitlement / registrations / publisher) per
  test — each stub records its calls so tests can assert the exact
  downstream interaction sequence;
- ``api_session`` is the *same* session the API uses, so tests can assert
  database state directly (no commit anywhere: the outer rollback cleans
  everything).
"""
import os
from collections.abc import Generator

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app import dependencies as app_deps
from app.eligibility.stub import StubSignupEligibilityClient
from app.entitlement.stub import StubEntitlementClient
from app.identity import UserContext
from app.models.base import Base
from app.models.business import (  # noqa: F401
    AcadEnrollment,
    AcadEnrollmentIdempotency,
    AcadLearningRecord,
    AcademyEventOutbox,
)
from app.publisher.stub import StubEventPublisher
from app.registrations.stub import StubRegistrationsClient

TEST_DB_URL = os.environ.get(
    "APP_DATABASE_TEST_URL",
    "postgresql+psycopg://postgres@127.0.0.1:5432/academy_enrollments_test",
)

ORG = "org-demo"
SITE_EAST = "site-east"

# fictional members (all invented for this order)
MEMBER_A = "member-east-001"   # has 8 entitlement slots
MEMBER_B = "member-east-002"   # has 0 entitlement slots (insufficient case)
MEMBER_W = "member-west-001"   # west-site member
STAFF = "user-academy-001"     # internal listener caller (fictional)


def _ensure_test_db(admin_url: str, test_url: str) -> None:
    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    dbname = test_url.rsplit("/", 1)[1]
    with admin.connect() as conn:
        exists = conn.execute(
            text("select 1 from pg_database where datname = :d"), {"d": dbname}
        ).scalar()
        if not exists:
            conn.execute(text(f'create database "{dbname}"'))
    admin.dispose()


@pytest.fixture(scope="session")
def pg_engine() -> Generator[Engine, None, None]:
    _ensure_test_db(
        os.environ.get(
            "APP_DATABASE_ADMIN_URL",
            "postgresql+psycopg://postgres@127.0.0.1:5432/postgres",
        ),
        TEST_DB_URL,
    )
    engine = create_engine(TEST_DB_URL, future=True)
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture()
def api_session(pg_engine: Engine) -> Generator[Session, None, None]:
    """The session the API layer runs on for this test (rolled back after)."""
    maker = sessionmaker(bind=pg_engine, autoflush=False, expire_on_commit=False, future=True)
    conn = pg_engine.connect()
    trans = conn.begin()
    session = maker(bind=conn)
    yield session
    session.close()
    trans.rollback()
    conn.close()


@pytest.fixture()
def eligibility_stub() -> StubSignupEligibilityClient:
    return StubSignupEligibilityClient()


@pytest.fixture()
def entitlement_stub() -> StubEntitlementClient:
    stub = StubEntitlementClient()
    stub.add_account(MEMBER_A, 8)
    stub.add_account(MEMBER_B, 0)
    stub.add_account(MEMBER_W, 3)
    return stub


@pytest.fixture()
def registrations_stub() -> StubRegistrationsClient:
    return StubRegistrationsClient()


@pytest.fixture()
def publisher_stub() -> StubEventPublisher:
    return StubEventPublisher()


@pytest.fixture()
def client(
    pg_engine: Engine,
    api_session: Session,
    eligibility_stub: StubSignupEligibilityClient,
    entitlement_stub: StubEntitlementClient,
    registrations_stub: StubRegistrationsClient,
    publisher_stub: StubEventPublisher,
) -> Generator[object, None, None]:
    def override_get_db():
        # Join the outer transaction for the whole test: no per-request
        # commit / rollback here (learned from order #1887 — handled business
        # errors must not roll the seed away, and nothing a test writes can
        # leak past the teardown rollback).
        yield api_session

    from fastapi.testclient import TestClient

    from app.main import app

    app.dependency_overrides[app_deps.get_db] = override_get_db
    app.dependency_overrides[app_deps.get_session] = override_get_db
    app.dependency_overrides[app_deps.get_eligibility_client] = lambda: eligibility_stub
    app.dependency_overrides[app_deps.get_entitlement_client] = lambda: entitlement_stub
    app.dependency_overrides[app_deps.get_registrations_client] = lambda: registrations_stub
    app.dependency_overrides[app_deps.get_publisher] = lambda: publisher_stub
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


# fictional headers (identity convention: X-Org-Id / X-Site-Id / X-User-Id)
HEADERS_MEMBER = {"X-Org-Id": ORG, "X-Site-Id": SITE_EAST, "X-User-Id": MEMBER_A}
HEADERS_MEMBER_B = {"X-Org-Id": ORG, "X-Site-Id": SITE_EAST, "X-User-Id": MEMBER_B}
HEADERS_MEMBER_W = {"X-Org-Id": ORG, "X-Site-Id": "site-west", "X-User-Id": MEMBER_W}
HEADERS_STAFF = {"X-Org-Id": ORG, "X-Site-Id": SITE_EAST, "X-User-Id": STAFF,
                 "X-User-Role": "integration"}

USER_MEMBER = UserContext(user_id=MEMBER_A, org_id=ORG, site_id=SITE_EAST)
USER_STAFF = UserContext(user_id=STAFF, org_id=ORG, site_id=SITE_EAST)

# fictional course sessions (seeded into the eligibility stub by the tests)
SESSION_OPEN = "6f0a3d1e-1111-4c2a-9a01-000000000001"   # can_signup, entitlement, public
SESSION_WAIT = "6f0a3d1e-1111-4c2a-9a01-000000000002"   # waitlist_available, entitlement
SESSION_CLOSED = "6f0a3d1e-1111-4c2a-9a01-000000000003"  # closed (AC4)
SESSION_REVIEW = "6f0a3d1e-1111-4c2a-9a01-000000000004"  # can_signup -> pending_review
SESSION_FREE = "6f0a3d1e-1111-4c2a-9a01-000000000005"   # can_signup, fee_mode=none
EVENT_OPEN = "evt-9001"
EVENT_WAIT = "evt-9002"
EVENT_REVIEW = "evt-9004"
EVENT_FREE = "evt-9005"


def seed_sessions(eligibility_stub: StubSignupEligibilityClient) -> None:
    from app.eligibility.interface import SessionSignupInfo

    eligibility_stub.set_session(SessionSignupInfo(
        session_id=SESSION_OPEN, course_id="3c2b1a0e-4444-4d3e-8a01-0000000000aa",
        event_id=EVENT_OPEN, signup_state="can_signup", fee_mode="entitlement",
        audience="public"))
    eligibility_stub.set_session(SessionSignupInfo(
        session_id=SESSION_WAIT, course_id="3c2b1a0e-4444-4d3e-8a01-0000000000aa",
        event_id=EVENT_WAIT, signup_state="waitlist_available", fee_mode="entitlement",
        audience="member_only"))
    eligibility_stub.set_session(SessionSignupInfo(
        session_id=SESSION_CLOSED, course_id=None,
        event_id=EVENT_OPEN, signup_state="closed", fee_mode="entitlement",
        audience="public"))
    eligibility_stub.set_session(SessionSignupInfo(
        session_id=SESSION_REVIEW, course_id=None,
        event_id=EVENT_REVIEW, signup_state="can_signup", fee_mode="entitlement",
        audience="member_only"))
    eligibility_stub.set_session(SessionSignupInfo(
        session_id=SESSION_FREE, course_id=None,
        event_id=EVENT_FREE, signup_state="can_signup", fee_mode="none",
        audience="public"))
