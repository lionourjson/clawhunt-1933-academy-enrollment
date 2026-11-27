"""Enrollment flow (work order #1933, 本单范围 step by step).

POST /api/mini/academy/sessions/{sid}/enrollments flow, exactly as the work
order numbers it:

①调用报名资格校验服务，结果不是 can_signup 或 waitlist_available 时返回 409
  与 signup_state                                  -> check_eligibility()
②非候补且 fee_mode=entitlement 时调用权益服务扣减 1 门  -> _maybe_deduct()
③调用活动模块 POST /api/internal/events/{event_id}/registrations
  （传 contact_id 或非会员授权信息，source=academy），得到 registration_id
  与状态（registered、waitlisted、pending_review）  -> _call_activity()
④写 acad_enrollment                                -> _persist_enrollment()
⑤会员报名同时写一条 status=enrolled 的学习记录        -> _maybe_learning_record()
⑥发出 academy.enrollment.created 事件（非会员由线索同步消费者处理）
                                                   -> _emit_created_event()
步骤③失败时回滚步骤②的扣减                          -> refund compensation in
                                                       enroll() failure path
接口幂等：请求头 Idempotency-Key 相同的重复请求返回第一次的结果
                                                   -> _replay_idempotent()
候补报名不扣权益，候补转正时再扣（监听活动模块 registration.promoted 事件）
                                                   -> handle_registration_promoted()

Interpretations the work order leaves open (all stated in README §7):
- 「会员报名同时写一条 status=enrolled 的学习记录」: the learning record is
  written for MEMBERS whose registration_state is `registered`.  A waitlisted
  member is not enrolled yet — the promoted-listener writes the record when
  the member is promoted; pending_review writes nothing (not confirmed).
- Deduction failure of step ② (no slots left) -> 409 40901
  entitlement_insufficient (the work order names no status; business-state
  conflict).
- Activity-module failure of step ③ -> HTTP 502, deduction refunded (AC1).
- Non-members have no entitlement account: fee_mode=entitlement + non-member
  deducts nothing, entitlement_remaining=null in the response.
- Idempotency: the first response body + status are stored in the same
  transaction as the enrollment; a failed attempt rolls the key away so the
  client can retry with the same key. Same key + different request body ->
  409. PostgreSQL transaction advisory locks serialize matching request keys
  and natural enrollment identities before external effects; a keyless
  duplicate is rejected before any second deduction or registration call.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.eligibility.interface import SessionNotFoundError, SessionSignupInfo, SignupEligibilityClient
from app.entitlement.interface import Deduction, EntitlementClient
from app.errors import conflict, dependency_failed, entitlement_failed, not_eligible, not_found
from app.identity import UserContext
from app.models.base import soft_delete_filter, utcnow
from app.models.business import (
    AcadEnrollment,
    AcadEnrollmentIdempotency,
    AcadLearningRecord,
    AcademyEventOutbox,
)
from app.publisher.interface import EventPublisher
from app.registrations.interface import ActivityRegistrationsClient, RegistrationsError

ENROLLABLE_STATES = ("can_signup", "waitlist_available")
ENROLLMENT_CREATED_EVENT = "academy.enrollment.created"
PROMOTED_EVENT = "registration.promoted"

# registration_state -> academy-side enrollment status (1:1 in this order)
_STATE_TO_STATUS = {
    "registered": "enrolled",
    "waitlisted": "waitlisted",
    "pending_review": "pending_review",
}


@dataclass(frozen=True)
class EnrollmentRequest:
    """Normalized identity of one enrollment request (schema validated)."""

    session_id: str
    user: UserContext
    is_member: bool
    contact_id: str | None
    non_member_name: str | None
    non_member_phone: str | None
    idempotency_key: str | None

    def fingerprint(self) -> str:
        """sha256 of the canonical identity fields — same key + different
        request -> 409 (H7)."""
        basis = json.dumps(
            {
                "session_id": self.session_id,
                "user_id": self.user.user_id,
                "org_id": self.user.org_id,
                "site_id": self.user.site_id,
                "is_member": self.is_member,
                "contact_id": self.contact_id,
                "non_member_name": self.non_member_name,
                "non_member_phone": self.non_member_phone,
            },
            sort_keys=True,
            ensure_ascii=False,
        )
        return hashlib.sha256(basis.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class EnrollOutcome:
    status_code: int  # 201 fresh / replayed original status
    data: dict  # enrollment_id, registration_state, entitlement_remaining
    replayed: bool


# ---------------------------------------------------------------------------
# step ① eligibility
# ---------------------------------------------------------------------------
def check_eligibility(
    eligibility: SignupEligibilityClient, session_id: str
) -> SessionSignupInfo:
    """Work-order step ①.  Unknown session -> 404; a state that is neither
    can_signup nor waitlist_available -> 409 with signup_state (AC4)."""
    try:
        info = eligibility.get_signup_info(session_id)
    except SessionNotFoundError as exc:
        raise not_found(f"session {session_id} not found") from exc
    if info.signup_state not in ENROLLABLE_STATES:
        raise not_eligible(info.signup_state)
    return info


# ---------------------------------------------------------------------------
# idempotency replay and concurrency serialization
# ---------------------------------------------------------------------------
def _lock_idempotency_key(db: Session, req: EnrollmentRequest) -> None:
    """Serialize the same enrollment identity before any external side effect.

    PostgreSQL transaction advisory locks cover both the natural enrollment
    identity (also when the caller omits Idempotency-Key) and, when present,
    the request key. Taking sorted lock ids avoids lock-order deadlocks when
    two requests share different subsets of those identities.
    """
    natural_identity = (
        req.user.org_id,
        req.user.site_id,
        req.session_id,
        req.user.user_id if req.is_member else (req.non_member_phone or ""),
    )
    materials = ["enrollment\0" + "\0".join(natural_identity)]
    if req.idempotency_key:
        materials.append(f"idempotency\0{req.user.org_id}\0{req.idempotency_key}")
    lock_keys = {
        int.from_bytes(hashlib.sha256(material.encode("utf-8")).digest()[:8], "big", signed=True)
        for material in materials
    }
    for lock_key in sorted(lock_keys):
        db.execute(select(func.pg_advisory_xact_lock(lock_key)))


def _replay_idempotent(db: Session, req: EnrollmentRequest) -> EnrollOutcome | None:
    key = req.idempotency_key
    if not key:
        return None
    row = db.scalars(
        select(AcadEnrollmentIdempotency).where(
            AcadEnrollmentIdempotency.org_id == req.user.org_id,
            AcadEnrollmentIdempotency.idempotency_key == key,
            soft_delete_filter(AcadEnrollmentIdempotency),
        )
    ).first()
    if row is None:
        return None
    if row.request_fingerprint != req.fingerprint():
        raise conflict(
            "Idempotency-Key was already used with a different request",
            data={"idempotency_key": key},
        )
    return EnrollOutcome(status_code=row.status_code, data=dict(row.response_body), replayed=True)


def _store_idempotent(
    db: Session, req: EnrollmentRequest, enrollment_id: uuid.UUID, outcome: EnrollOutcome
) -> None:
    """Same-transaction idempotency storage; a rollback of the enrollment
    transaction takes the key away with it (retry with the same key works)."""
    key = req.idempotency_key
    if not key:
        return
    row = AcadEnrollmentIdempotency(
        org_id=req.user.org_id,
        site_id=req.user.site_id,
        created_by=req.user.user_id,
        idempotency_key=key,
        request_fingerprint=req.fingerprint(),
        enrollment_id=enrollment_id,
        status_code=outcome.status_code,
        response_body=dict(outcome.data),
    )
    # SAVEPOINT: a concurrent winner keeps its commit; this loser compensates
    # and rolls its whole transaction back (enroll() catches this).
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
    except IntegrityError:
        raise conflict(
            "enrollment already created by a concurrent request with the same Idempotency-Key",
            data={"idempotency_key": key},
        )


# ---------------------------------------------------------------------------
# duplicate defense (H7)
# ---------------------------------------------------------------------------
def _reject_local_duplicate(db: Session, req: EnrollmentRequest) -> None:
    """Local duplicate防线 (the eligibility service stays the authority):
    same member + same session (or same non-member phone + same session),
    non-deleted -> 409 already_signed_up."""
    if req.is_member:
        existing = db.scalars(
            select(AcadEnrollment).where(
                AcadEnrollment.org_id == req.user.org_id,
                AcadEnrollment.session_id == uuid.UUID(req.session_id),
                AcadEnrollment.member_user_id == req.user.user_id,
                AcadEnrollment.is_member.is_(True),
                soft_delete_filter(AcadEnrollment),
            )
        ).first()
    else:
        existing = db.scalars(
            select(AcadEnrollment).where(
                AcadEnrollment.org_id == req.user.org_id,
                AcadEnrollment.session_id == uuid.UUID(req.session_id),
                AcadEnrollment.non_member_phone == req.non_member_phone,
                AcadEnrollment.is_member.is_(False),
                soft_delete_filter(AcadEnrollment),
            )
        ).first()
    if existing is not None:
        raise conflict(
            "this identity already has an enrollment for the session",
            data={"signup_state": "already_signed_up", "enrollment_id": str(existing.id)},
        )


# ---------------------------------------------------------------------------
# step ② entitlement deduction
# ---------------------------------------------------------------------------
def _maybe_deduct(
    entitlement: EntitlementClient, req: EnrollmentRequest, info: SessionSignupInfo,
    is_waitlist: bool,
) -> Deduction | None:
    """非候补且 fee_mode=entitlement 时扣减 1 门.  Waitlist enrollments do NOT
    deduct here (AC3) — the promoted-listener deducts on promotion."""
    if is_waitlist or info.fee_mode != "entitlement" or not req.is_member:
        return None
    try:
        return entitlement.deduct(req.user.user_id, info.session_id, quantity=1)
    except Exception as exc:
        remaining = getattr(exc, "remaining", None)
        raise entitlement_failed(remaining if isinstance(remaining, int) else None) from exc


# ---------------------------------------------------------------------------
# step ③ activity module
# ---------------------------------------------------------------------------
def _activity_payload(req: EnrollmentRequest) -> dict:
    """「传 contact_id 或非会员授权信息，source=academy」."""
    payload: dict = {"source": "academy"}
    if req.is_member:
        payload["contact_id"] = req.contact_id
        payload["member_user_id"] = req.user.user_id
    else:
        payload["non_member"] = {
            "name": req.non_member_name,
            "phone": req.non_member_phone,
            "consent": True,
        }
    return payload


def _call_activity(
    registrations: ActivityRegistrationsClient, info: SessionSignupInfo, req: EnrollmentRequest
):
    try:
        return registrations.create_registration(info.event_id, _activity_payload(req))
    except RegistrationsError as exc:
        raise dependency_failed(f"activity module failed: {exc.message}") from exc


# ---------------------------------------------------------------------------
# step ④⑤⑥ persistence + event
# ---------------------------------------------------------------------------
def _persist_enrollment(
    db: Session, req: EnrollmentRequest, info: SessionSignupInfo,
    registration_id: str, state: str, deduction: Deduction | None,
) -> AcadEnrollment:
    is_waitlist = state == "waitlisted"
    row = AcadEnrollment(
        org_id=req.user.org_id,
        site_id=req.user.site_id,
        created_by=req.user.user_id,
        session_id=uuid.UUID(req.session_id),
        course_id=uuid.UUID(info.course_id) if info.course_id else None,
        member_user_id=req.user.user_id,
        contact_id=req.contact_id if req.is_member else None,
        non_member_name=req.non_member_name if not req.is_member else None,
        non_member_phone=req.non_member_phone if not req.is_member else None,
        is_member=req.is_member,
        source="academy",
        event_id=info.event_id,
        registration_id=registration_id,
        registration_state=state,
        status=_STATE_TO_STATUS[state],
        fee_mode=info.fee_mode,
        # 候补不扣（转正时再扣）；pending_review 在步骤②已按「非候补」扣减
        entitlement_deducted=deduction is not None,
        entitlement_deduction_id=deduction.deduction_id if deduction else None,
        idempotency_key=req.idempotency_key,
    )
    db.add(row)
    db.flush()
    return row


def _maybe_learning_record(
    db: Session, req: EnrollmentRequest, info: SessionSignupInfo,
    row: AcadEnrollment, state: str,
) -> AcadLearningRecord | None:
    """⑤会员报名同时写一条 status=enrolled 的学习记录 — members whose
    registration turned out `registered`; waitlisted members get theirs from
    the promoted-listener; pending_review writes nothing."""
    if not req.is_member or state != "registered":
        return None
    record = AcadLearningRecord(
        org_id=req.user.org_id,
        site_id=req.user.site_id,
        created_by=req.user.user_id,
        enrollment_id=row.id,
        session_id=row.session_id,
        course_id=row.course_id,
        member_user_id=req.user.user_id,
        status="enrolled",
    )
    db.add(record)
    db.flush()
    return record


def _emit_created_event(
    db: Session, publisher: EventPublisher, req: EnrollmentRequest, row: AcadEnrollment,
) -> None:
    """⑥academy.enrollment.created — payload marks is_member so the lead-sync
    consumer can pick up non-member enrollments (工单括号说明)."""
    payload = {
        "enrollment_id": str(row.id),
        "session_id": str(row.session_id),
        "course_id": str(row.course_id) if row.course_id else None,
        "registration_id": row.registration_id,
        "registration_state": row.registration_state,
        "status": row.status,
        "is_member": row.is_member,
        "source": row.source,
        "org_id": row.org_id,
        "site_id": row.site_id,
    }
    db.add(AcademyEventOutbox(
        org_id=row.org_id,
        site_id=row.site_id,
        created_by=req.user.user_id,
        enrollment_id=row.id,
        event_type=ENROLLMENT_CREATED_EVENT,
        payload=payload,
    ))
    db.flush()  # autoflush=False：不 flush 查询看不到 pending 行（测试抓出过）
    publisher.publish(ENROLLMENT_CREATED_EVENT, payload)


# ---------------------------------------------------------------------------
# main entry
# ---------------------------------------------------------------------------
def enroll(
    db: Session,
    eligibility: SignupEligibilityClient,
    entitlement: EntitlementClient,
    registrations: ActivityRegistrationsClient,
    publisher: EventPublisher,
    req: EnrollmentRequest,
) -> EnrollOutcome:
    """Full work-order flow; returns the response data (201 fresh or replayed).

    Commit policy: this function NEVER commits — app/db.py commits after a
    successful request, and any raised AppError makes it roll the transaction
    back (a failed attempt leaves no enrollment row and no idempotency key).
    The entitlement deduction is an external side effect, so failure paths
    compensate explicitly (refund) before raising."""
    _lock_idempotency_key(db, req)
    replayed = _replay_idempotent(db, req)
    if replayed is not None:
        return replayed

    info = check_eligibility(eligibility, req.session_id)  # ①
    is_waitlist = info.signup_state == "waitlist_available"
    _reject_local_duplicate(db, req)  # H7

    deduction = _maybe_deduct(entitlement, req, info, is_waitlist)  # ②
    try:
        result = _call_activity(registrations, info, req)  # ③
    except Exception:
        if deduction is not None:
            entitlement.refund(deduction.deduction_id)  # 步骤③失败回滚扣减（AC1）
        raise

    row = _persist_enrollment(db, req, info, result.registration_id, result.state, deduction)  # ④
    _maybe_learning_record(db, req, info, row, result.state)  # ⑤
    _emit_created_event(db, publisher, req, row)  # ⑥

    if req.is_member:
        remaining = deduction.remaining if deduction else entitlement.remaining(req.user.user_id)
    else:
        remaining = None  # 非会员无权益账户
    outcome = EnrollOutcome(
        status_code=201,
        data={
            "enrollment_id": str(row.id),
            "registration_state": row.registration_state,
            "entitlement_remaining": remaining,
        },
        replayed=False,
    )
    _store_idempotent(db, req, row.id, outcome)
    return outcome


# ---------------------------------------------------------------------------
# promotion listener (候补转正)
# ---------------------------------------------------------------------------
def handle_registration_promoted(
    db: Session,
    entitlement: EntitlementClient,
    user: UserContext,
    registration_id: str,
) -> dict:
    """「候补报名不扣权益，候补转正时再扣（监听活动模块 registration.promoted
    事件）」.

    No message bus in this order: the real bus (or the activity module's
    webhook) calls the HTTP trigger route, which lands here.  Replay-safe: a
    promoted event for an enrollment that is no longer waitlisted is a no-op
    (no double deduction, no duplicate learning record)."""
    row = db.scalars(
        select(AcadEnrollment).where(
            AcadEnrollment.org_id == user.org_id,
            AcadEnrollment.site_id == user.site_id,
            AcadEnrollment.registration_id == registration_id,
            soft_delete_filter(AcadEnrollment),
        )
    ).first()
    if row is None:
        raise not_found(f"no enrollment for registration {registration_id}")

    if row.registration_state != "waitlisted":
        # replayed / already-promoted event: idempotent no-op
        return _promotion_response(row, entitlement, promoted=False)

    deduction = None
    if row.fee_mode == "entitlement" and row.is_member:
        try:
            deduction = entitlement.deduct(row.member_user_id, str(row.session_id), quantity=1)
        except Exception as exc:
            remaining = getattr(exc, "remaining", None)
            raise entitlement_failed(remaining if isinstance(remaining, int) else None) from exc

    row.registration_state = "registered"
    row.status = "enrolled"
    row.promoted_at = utcnow()
    row.entitlement_deducted = deduction is not None
    row.entitlement_deduction_id = deduction.deduction_id if deduction else row.entitlement_deduction_id

    # ⑤补写学习记录（候补时没写）
    if row.is_member:
        exists = db.scalars(
            select(AcadLearningRecord).where(
                AcadLearningRecord.org_id == user.org_id,
                AcadLearningRecord.enrollment_id == row.id,
                soft_delete_filter(AcadLearningRecord),
            )
        ).first()
        if exists is None:
            db.add(AcadLearningRecord(
                org_id=row.org_id,
                site_id=row.site_id,
                created_by=user.user_id,
                enrollment_id=row.id,
                session_id=row.session_id,
                course_id=row.course_id,
                member_user_id=row.member_user_id,
                status="enrolled",
            ))

    db.flush()
    return _promotion_response(row, entitlement, promoted=True)


def _promotion_response(row: AcadEnrollment, entitlement: EntitlementClient,
                        promoted: bool) -> dict:
    """Members report the live account balance; non-members report null."""
    remaining = entitlement.remaining(row.member_user_id) if row.is_member else None
    return {
        "enrollment_id": str(row.id),
        "registration_state": row.registration_state,
        "entitlement_remaining": remaining,
        "promoted": promoted,
    }


def enrollment_to_dict(row: AcadEnrollment, entitlement: EntitlementClient) -> dict:
    """Inspection/read helper projection (README documents it as such)."""
    remaining = None
    if row.is_member:
        remaining = entitlement.remaining(row.member_user_id)
    return {
        "enrollment_id": str(row.id),
        "session_id": str(row.session_id),
        "course_id": str(row.course_id) if row.course_id else None,
        "member_user_id": row.member_user_id,
        "is_member": row.is_member,
        "source": row.source,
        "event_id": row.event_id,
        "registration_id": row.registration_id,
        "registration_state": row.registration_state,
        "status": row.status,
        "fee_mode": row.fee_mode,
        "entitlement_deducted": row.entitlement_deducted,
        "entitlement_remaining": remaining,
        "idempotency_key": row.idempotency_key,
        "promoted_at": row.promoted_at.isoformat() if row.promoted_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }
