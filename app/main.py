"""FastAPI application for order #1933: mini-program offline-course enrollment.

Work-order route:
- POST /api/mini/academy/sessions/{sid}/enrollments   the enrollment flow
  (eligibility -> entitlement deduction -> activity-module registration ->
  enrollment row -> learning record -> academy.enrollment.created event,
  Idempotency-Key replay, waitlist promotion via listener).

Event listener (no message bus yet; the real bus / webhook calls it):
- POST /api/internal/academy/listeners/registration-promoted   候补转正:
  deduct 1 slot, state -> registered, write the member learning record.

Read/inspection helper (documented in README):
- GET  /api/mini/academy/enrollments/{enrollment_id}

Tenant / identity headers: X-Org-Id, X-Site-Id, X-User-Id (same as orders
#1873 / #1887 / #1895 / #1898 / #1899).

Envelope convention (same as the orders above):
- AppError(status, code)     -> HTTP status + its business code (404 -> 40400,
  409 -> 40900 not eligible / duplicate / key reuse, 409 -> 40901
  entitlement_insufficient, 502 -> 50200 activity module failed)
- HTTPException(status)      -> HTTP status, code status*100
- RequestValidationError     -> HTTP 422, code 42200
"""
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session
from uuid import UUID

from app import schemas
from app.db import get_db
from app.dependencies import (
    get_eligibility_client,
    get_entitlement_client,
    get_internal_user_context,
    get_publisher,
    get_registrations_client,
    get_session as get_db_session,
    get_user_context,
)
from app.eligibility.interface import SignupEligibilityClient
from app.enrollment import service
from app.enrollment.service import EnrollmentRequest
from app.entitlement.interface import EntitlementClient
from app.errors import AppError, not_found
from app.identity import UserContext
from app.models.base import soft_delete_filter
from app.models.business import AcadEnrollment
from app.publisher.interface import EventPublisher
from app.registrations.interface import ActivityRegistrationsClient

app = FastAPI(title="Member Space Platform · Mini-program offline-course enrollment (#1933)")


def _envelope(code: int = 0, message: str = "ok", data=None, meta=None) -> dict:
    return {"code": code, "message": message, "data": data, "meta": meta}


@app.exception_handler(AppError)
async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content=_envelope(code=exc.code, message=exc.message, data=exc.data),
    )


@app.exception_handler(HTTPException)
async def http_error_handler(request: Request, exc: HTTPException) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content=_envelope(code=exc.status_code * 100, message=str(exc.detail)),
    )


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    # pydantic-2 model_validator errors carry the raw ValueError inside ctx,
    # which is not JSON-serializable — stringify it (keep everything else).
    errors = []
    for err in exc.errors():
        clean = {k: v for k, v in err.items() if k != "ctx"}
        ctx = err.get("ctx") or {}
        if isinstance(ctx.get("error"), Exception):
            clean["ctx"] = {"error": str(ctx["error"])}
        elif ctx:
            clean["ctx"] = ctx
        errors.append(clean)
    return JSONResponse(
        status_code=422,
        content=_envelope(code=42200, message="validation error", data={"errors": errors}),
    )


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True}


# --------------------------------------------------------------------------
# work-order route: mini-program enrollment
# --------------------------------------------------------------------------
@app.post("/api/mini/academy/sessions/{session_id}/enrollments", status_code=201)
def enroll(
    session_id: str,
    payload: schemas.EnrollmentCreate,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", max_length=200),
    user: UserContext = Depends(get_user_context),
    eligibility: SignupEligibilityClient = Depends(get_eligibility_client),
    entitlement: EntitlementClient = Depends(get_entitlement_client),
    registrations: ActivityRegistrationsClient = Depends(get_registrations_client),
    publisher: EventPublisher = Depends(get_publisher),
    db: Session = Depends(get_db_session),
) -> JSONResponse:
    """POST /api/mini/academy/sessions/{sid}/enrollments (工作单路由).

    201 fresh enrollment; an Idempotency-Key replay answers the FIRST
    response (status and body) without touching any downstream client."""
    req = EnrollmentRequest(
        session_id=session_id,
        user=user,
        is_member=payload.contact_id is not None,
        contact_id=payload.contact_id,
        non_member_name=payload.non_member.name if payload.non_member else None,
        non_member_phone=payload.non_member.phone if payload.non_member else None,
        idempotency_key=(idempotency_key or None) or None,  # empty string counts as absent
    )
    outcome = service.enroll(db, eligibility, entitlement, registrations, publisher, req)
    return JSONResponse(
        status_code=outcome.status_code,
        content=_envelope(data=outcome.data, meta={"requested_by": user.user_id,
                                                   "replayed": outcome.replayed}),
    )


# --------------------------------------------------------------------------
# promotion listener (候补转正) — real bus / activity-module webhook calls it
# --------------------------------------------------------------------------
@app.post("/api/internal/academy/listeners/registration-promoted")
def registration_promoted(
    payload: schemas.RegistrationPromotedEvent,
    user: UserContext = Depends(get_internal_user_context),
    entitlement: EntitlementClient = Depends(get_entitlement_client),
    db: Session = Depends(get_db_session),
) -> dict:
    data = service.handle_registration_promoted(db, entitlement, user,
                                                payload.data.registration_id)
    return _envelope(data=data, meta={"requested_by": user.user_id})


# --------------------------------------------------------------------------
# read/inspection helper (documented in README as inspection surface)
# --------------------------------------------------------------------------
@app.get("/api/mini/academy/enrollments/{enrollment_id}")
def get_enrollment(
    enrollment_id: str,
    user: UserContext = Depends(get_user_context),
    entitlement: EntitlementClient = Depends(get_entitlement_client),
    db: Session = Depends(get_db_session),
) -> dict:
    try:
        eid = UUID(enrollment_id)
    except ValueError as exc:
        raise not_found(f"enrollment {enrollment_id} not found") from exc
    row = db.scalars(
        select(AcadEnrollment).where(
            AcadEnrollment.org_id == user.org_id,
            AcadEnrollment.site_id == user.site_id,
            AcadEnrollment.id == eid,
            soft_delete_filter(AcadEnrollment),
        )
    ).first()
    if row is None:
        raise not_found(f"enrollment {enrollment_id} not found")
    return _envelope(
        data=service.enrollment_to_dict(row, entitlement),
        meta={"requested_by": user.user_id},
    )
