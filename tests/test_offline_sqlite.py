"""Offline integration check for the real enrollment service and idempotency flow."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import uuid

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.eligibility.interface import SessionSignupInfo
from app.eligibility.stub import StubSignupEligibilityClient
from app.entitlement.stub import StubEntitlementClient
from app.enrollment.service import EnrollmentRequest, enroll
from app.identity import UserContext
from app.models.base import Base
from app.models.business import AcadEnrollment, AcadEnrollmentIdempotency
from app.publisher.stub import StubEventPublisher
from app.registrations.stub import StubRegistrationsClient


def test_sqlite_offline_concurrent_same_key_has_one_side_effect_set(tmp_path):
    """Two independent SQLite sessions replay one committed result without PG."""
    engine = create_engine(
        f"sqlite:///{tmp_path / 'offline-enrollment.db'}",
        connect_args={"timeout": 10},
    )
    Base.metadata.create_all(engine)
    maker = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    eligibility = StubSignupEligibilityClient()
    user_id = f"member-{uuid.uuid4()}"
    org_id = f"org-{uuid.uuid4()}"
    session_id = str(uuid.uuid4())
    eligibility.set_session(SessionSignupInfo(
        session_id=session_id,
        course_id=None,
        event_id="evt-offline",
        signup_state="can_signup",
        fee_mode="entitlement",
        audience="public",
    ))
    entitlement = StubEntitlementClient()
    entitlement.add_account(user_id, 8)
    registrations = StubRegistrationsClient()
    publisher = StubEventPublisher()
    request = EnrollmentRequest(
        session_id=session_id,
        user=UserContext(user_id=user_id, org_id=org_id, site_id="site-offline"),
        is_member=True,
        contact_id="contact-offline",
        non_member_name=None,
        non_member_phone=None,
        idempotency_key="offline-same-key",
    )
    barrier = Barrier(2)

    def run_request(_):
        db = maker()
        try:
            # Mirror a test harness that has already autobegun a SQLAlchemy
            # Session transaction with a read before calling the service.
            db.scalars(select(AcadEnrollmentIdempotency)).all()
            assert db.in_transaction()
            barrier.wait(timeout=5)
            result = enroll(db, eligibility, entitlement, registrations, publisher, request)
            db.commit()
            return result
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(run_request, range(2)))

        assert [outcome.status_code for outcome in outcomes] == [201, 201]
        assert outcomes[0].data == outcomes[1].data
        assert sorted(outcome.replayed for outcome in outcomes) == [False, True]
        assert len(entitlement.active_deductions(user_id)) == 1
        assert len(registrations.calls) == 1
        with maker() as db:
            assert len(db.scalars(select(AcadEnrollment)).all()) == 1
            assert len(db.scalars(select(AcadEnrollmentIdempotency)).all()) == 1
    finally:
        engine.dispose()
