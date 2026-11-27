"""Wiring of the dependency piles.

The service only knows the *interfaces* (app/eligibility/interface.py
SignupEligibilityClient, app/entitlement/interface.py EntitlementClient,
app/registrations/interface.py ActivityRegistrationsClient,
app/publisher/interface.py EventPublisher).  This module binds the piles:

- eligibility  -> StubSignupEligibilityClient (the real signup-state service
                 comes with the S3-MINI course-detail work order — swap
                 get_eligibility_client here);
- entitlement  -> StubEntitlementClient (real entitlement/权益 service is a
                 separate work order — swap get_entitlement_client here);
- registrations-> StubRegistrationsClient by default (work order: 活动模块
                 先用 mock); APP_REGISTRATIONS_CLIENT=http selects
                 HttpRegistrationsClient against APP_REGISTRATIONS_BASE_URL —
                 swap point;
- publisher    -> StubEventPublisher (a real message bus replaces
                 get_publisher; the academy_event_outbox table is the durable
                 integration point).

The service functions and the tests stay unchanged when the real clients land.
"""
from collections.abc import Generator

from fastapi import Depends, Header, HTTPException
from sqlalchemy.orm import Session

from app import config
from app.db import get_db
from app.eligibility.interface import SignupEligibilityClient
from app.eligibility.stub import StubSignupEligibilityClient
from app.entitlement.interface import EntitlementClient
from app.entitlement.stub import StubEntitlementClient
from app.identity import UserContext
from app.publisher.interface import EventPublisher
from app.publisher.stub import StubEventPublisher
from app.registrations.http import HttpRegistrationsClient
from app.registrations.interface import ActivityRegistrationsClient
from app.registrations.stub import StubRegistrationsClient

_eligibility_singleton = StubSignupEligibilityClient()
_entitlement_singleton = StubEntitlementClient()
_registrations_stub_singleton = StubRegistrationsClient()
_publisher_singleton = StubEventPublisher()


def get_eligibility_client() -> SignupEligibilityClient:
    """Swap for the real signup-eligibility service client here (S3-MINI)."""
    return _eligibility_singleton


def get_entitlement_client() -> EntitlementClient:
    """Swap for the real entitlement service client here."""
    return _entitlement_singleton


def get_registrations_client() -> ActivityRegistrationsClient:
    """Swap for the real activity-module client here (S6-ACT).

    APP_REGISTRATIONS_CLIENT=stub (default) keeps the in-process mock the
    work order asked for; APP_REGISTRATIONS_CLIENT=http points
    HttpRegistrationsClient at APP_REGISTRATIONS_BASE_URL."""
    if config.REGISTRATIONS_CLIENT == "http":
        return HttpRegistrationsClient(
            config.REGISTRATIONS_BASE_URL, timeout_seconds=config.REGISTRATIONS_TIMEOUT_SECONDS
        )
    return _registrations_stub_singleton


def get_publisher() -> EventPublisher:
    """Swap for the real message-bus publisher here (outbox stays)."""
    return _publisher_singleton


def get_user_context(
    x_org_id: str = Header(..., min_length=1, max_length=64),
    x_site_id: str = Header(default="site-global", max_length=64),
    x_user_id: str = Header(..., min_length=1, max_length=64),
    x_user_role: str = Header(default="member", alias="X-User-Role", max_length=32),
) -> UserContext:
    """Identity claims supplied by the trusted authentication gateway."""
    return UserContext(
        user_id=x_user_id, org_id=x_org_id, site_id=x_site_id, role=x_user_role
    )


def get_internal_user_context(
    user: UserContext = Depends(get_user_context),
) -> UserContext:
    """Restrict event-triggered mutations to the integration service role."""
    if user.role != "integration":
        raise HTTPException(status_code=403, detail="integration role required")
    return user


def get_session() -> Generator[Session, None, None]:
    """Same session lifecycle as get_db, named separately for clarity."""
    yield from get_db()
