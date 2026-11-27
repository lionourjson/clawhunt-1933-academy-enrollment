"""Acceptance criteria tests — 逐字对应工单验收标准（中文原文引用）。"""
from sqlalchemy import select

from app.models.business import AcadEnrollment
from tests.conftest import (
    HEADERS_MEMBER,
    HEADERS_STAFF,
    MEMBER_A,
    MEMBER_B,
    ORG,
    SESSION_CLOSED,
    SESSION_OPEN,
    SESSION_WAIT,
    seed_sessions,
)

MEMBER_BODY = {"contact_id": "contact-1001"}


# AC1 「活动模块 mock 返回失败时，权益流水中没有残留扣减（测试通过）」
def test_ac1_activity_failure_refunds_deduction(client, eligibility_stub, entitlement_stub,
                                                registrations_stub, api_session):
    seed_sessions(eligibility_stub)
    entitlement_stub.add_account(MEMBER_A, 8)
    registrations_stub.fail_with(500)

    resp = client.post(f"/api/mini/academy/sessions/{SESSION_OPEN}/enrollments",
                       json=MEMBER_BODY, headers=HEADERS_MEMBER)
    assert resp.status_code == 502, resp.text
    body = resp.json()
    assert body["code"] == 50200
    assert "activity module failed" in body["message"]

    # 权益流水：先扣后退，没有残留扣减（refunded=True，账户余额回 8）
    assert len(entitlement_stub.calls) == 2
    assert entitlement_stub.calls[0]["op"] == "deduct"
    assert entitlement_stub.calls[1]["op"] == "refund"
    assert entitlement_stub.active_deductions(MEMBER_A) == []
    assert entitlement_stub.remaining(MEMBER_A) == 8
    # 报名行也被同一事务回滚
    assert api_session.scalars(select(AcadEnrollment)).all() == []


# AC2 「同一 Idempotency-Key 请求两次只产生一条报名与一条扣减（测试通过）」
def test_ac2_same_key_only_one_enrollment_and_one_deduction(client, eligibility_stub,
                                                            entitlement_stub,
                                                            registrations_stub, api_session):
    seed_sessions(eligibility_stub)
    entitlement_stub.add_account(MEMBER_A, 8)
    headers = {**HEADERS_MEMBER, "Idempotency-Key": "ac2-key-001"}

    first = client.post(f"/api/mini/academy/sessions/{SESSION_OPEN}/enrollments",
                        json=MEMBER_BODY, headers=headers)
    assert first.status_code == 201
    second = client.post(f"/api/mini/academy/sessions/{SESSION_OPEN}/enrollments",
                         json=MEMBER_BODY, headers=headers)
    assert second.status_code == 201
    assert second.json()["data"] == first.json()["data"]

    enrollments = api_session.scalars(select(AcadEnrollment)).all()
    assert len(enrollments) == 1  # 只一条报名
    deductions = entitlement_stub.active_deductions(MEMBER_A)
    assert len(deductions) == 1  # 只一条扣减
    assert entitlement_stub.remaining(MEMBER_A) == 7


# AC3 「候补报名不扣权益；收到 registration.promoted 事件后扣 1 门（测试通过）」
def test_ac3_waitlist_no_deduction_promotion_deducts_one(client, eligibility_stub,
                                                         entitlement_stub, registrations_stub,
                                                         api_session):
    seed_sessions(eligibility_stub)
    entitlement_stub.add_account(MEMBER_A, 8)
    registrations_stub.next_state = "waitlisted"

    enroll = client.post(f"/api/mini/academy/sessions/{SESSION_WAIT}/enrollments",
                         json=MEMBER_BODY, headers=HEADERS_MEMBER)
    assert enroll.status_code == 201
    assert enroll.json()["data"]["registration_state"] == "waitlisted"
    # 候补报名不扣权益
    assert entitlement_stub.calls == []
    assert entitlement_stub.remaining(MEMBER_A) == 8

    row = api_session.scalars(select(AcadEnrollment)).one()
    promoted = client.post("/api/internal/academy/listeners/registration-promoted",
                           json={"event_type": "registration.promoted",
                                 "data": {"registration_id": row.registration_id}},
                           headers=HEADERS_STAFF)
    assert promoted.status_code == 200
    # 收到 registration.promoted 事件后扣 1 门
    deductions = entitlement_stub.active_deductions(MEMBER_A)
    assert len(deductions) == 1
    assert deductions[0]["quantity"] == 1
    assert entitlement_stub.remaining(MEMBER_A) == 7


# AC4 「资格为 closed 时返回 409，响应体 signup_state=closed（测试通过）」
def test_ac4_closed_returns_409_with_signup_state(client, eligibility_stub, entitlement_stub,
                                                  registrations_stub, api_session):
    seed_sessions(eligibility_stub)
    entitlement_stub.add_account(MEMBER_A, 8)

    resp = client.post(f"/api/mini/academy/sessions/{SESSION_CLOSED}/enrollments",
                       json=MEMBER_BODY, headers=HEADERS_MEMBER)
    assert resp.status_code == 409
    body = resp.json()
    assert body["code"] == 40900
    assert body["data"] == {"signup_state": "closed"}  # 响应体 signup_state=closed
    # 没有扣减、没有活动模块调用、没有落库
    assert entitlement_stub.calls == []
    assert registrations_stub.calls == []
    assert api_session.scalars(select(AcadEnrollment)).all() == []
