"""Enrollment flow tests (工作单步骤①-⑥ 逐项 + 幂等 + 候补转正)."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import uuid

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import sessionmaker

from app.models.business import (
    AcadEnrollment,
    AcadEnrollmentIdempotency,
    AcadLearningRecord,
    AcademyEventOutbox,
)
from tests.conftest import (
    EVENT_OPEN,
    HEADERS_MEMBER,
    HEADERS_MEMBER_B,
    HEADERS_STAFF,
    MEMBER_A,
    ORG,
    SESSION_OPEN,
    SESSION_WAIT,
    seed_sessions,
)

MEMBER_BODY = {"contact_id": "contact-1001"}


def _seed(eligibility_stub) -> None:
    seed_sessions(eligibility_stub)


# ---------------------------------------------------------------------------
# 正常路径（H1）：会员 + entitlement 正常报名
# ---------------------------------------------------------------------------
def test_member_entitlement_enrollment_full_flow(client, eligibility_stub, entitlement_stub,
                                                 registrations_stub, publisher_stub, api_session):
    _seed(eligibility_stub)
    resp = client.post(f"/api/mini/academy/sessions/{SESSION_OPEN}/enrollments",
                       json=MEMBER_BODY, headers=HEADERS_MEMBER)
    assert resp.status_code == 201, resp.text
    data = resp.json()["data"]
    # B11: response fields
    assert set(data.keys()) == {"enrollment_id", "registration_state", "entitlement_remaining"}
    assert data["registration_state"] == "registered"
    assert data["entitlement_remaining"] == 7  # 8 - 1

    # ② deduction recorded in the ledger
    assert len(entitlement_stub.active_deductions(MEMBER_A)) == 1
    # ③ activity module called once with the documented payload
    assert len(registrations_stub.calls) == 1
    call = registrations_stub.calls[0]
    assert call["event_id"] == EVENT_OPEN
    assert call["payload"]["source"] == "academy"
    assert call["payload"]["contact_id"] == "contact-1001"
    assert "non_member" not in call["payload"]

    # ④ enrollment row
    row = api_session.scalars(select(AcadEnrollment).where(
        AcadEnrollment.org_id == ORG)).one()
    assert str(row.session_id) == SESSION_OPEN
    assert row.registration_id == call["registration_id"]
    assert row.registration_state == "registered"
    assert row.status == "enrolled"
    assert row.fee_mode == "entitlement"
    assert row.entitlement_deducted is True
    assert row.is_member is True
    assert row.source == "academy"

    # ⑤ learning record status=enrolled
    record = api_session.scalars(select(AcadLearningRecord).where(
        AcadLearningRecord.org_id == ORG)).one()
    assert record.enrollment_id == row.id
    assert record.status == "enrolled"
    assert record.member_user_id == MEMBER_A

    # ⑥ academy.enrollment.created — outbox row + publisher event
    outbox = api_session.scalars(select(AcademyEventOutbox).where(
        AcademyEventOutbox.org_id == ORG)).one()
    assert outbox.event_type == "academy.enrollment.created"
    assert outbox.payload["enrollment_id"] == str(row.id)
    assert outbox.payload["is_member"] is True
    assert outbox.payload["source"] == "academy"
    assert publisher_stub.events == [
        {"event_type": "academy.enrollment.created", "payload": outbox.payload}
    ]

    # ① eligibility consulted exactly once
    assert eligibility_stub.calls == [SESSION_OPEN]


def test_non_member_authorization_flow(client, eligibility_stub, entitlement_stub,
                                       registrations_stub, api_session):
    """非会员：授权信息传给活动模块，不扣权益（无权益账户），学习记录不写。"""
    _seed(eligibility_stub)
    body = {"non_member": {"name": "Lin Hai", "phone": "13800001111", "consent": True}}
    resp = client.post(f"/api/mini/academy/sessions/{SESSION_OPEN}/enrollments",
                       json=body, headers=HEADERS_MEMBER)
    assert resp.status_code == 201, resp.text
    data = resp.json()["data"]
    assert data["registration_state"] == "registered"
    assert data["entitlement_remaining"] is None  # 非会员无权益账户

    call = registrations_stub.calls[0]
    assert call["payload"]["non_member"] == {"name": "Lin Hai", "phone": "13800001111",
                                             "consent": True}
    assert "contact_id" not in call["payload"]
    assert entitlement_stub.calls == []  # 没有扣减调用
    # 学习记录只给会员：非会员不写
    records = api_session.scalars(select(AcadLearningRecord)).all()
    assert records == []
    row = api_session.scalars(select(AcadEnrollment)).one()
    assert row.is_member is False
    assert row.non_member_name == "Lin Hai"
    assert row.non_member_phone == "13800001111"
    # ⑥事件标记 is_member=false，线索同步消费者据此处理（README 对接点）
    outbox = api_session.scalars(select(AcademyEventOutbox)).one()
    assert outbox.payload["is_member"] is False


def test_non_entitlement_fee_mode_no_deduction(client, eligibility_stub, entitlement_stub,
                                               api_session):
    """fee_mode != entitlement 不扣减，remaining 报账户余额不扣。"""
    _seed(eligibility_stub)
    resp = client.post(f"/api/mini/academy/sessions/{SESSION_OPEN.replace('0001', '0005')}/enrollments",
                       json=MEMBER_BODY, headers=HEADERS_MEMBER)
    assert resp.status_code == 201, resp.text
    data = resp.json()["data"]
    assert data["entitlement_remaining"] == 8  # 未扣
    assert entitlement_stub.calls == []
    row = api_session.scalars(select(AcadEnrollment)).one()
    assert row.fee_mode == "none"
    assert row.entitlement_deducted is False


# ---------------------------------------------------------------------------
# 幂等（B9 / AC2）
# ---------------------------------------------------------------------------
def test_idempotency_key_replay_returns_first_result(client, eligibility_stub, entitlement_stub,
                                                     registrations_stub, api_session):
    _seed(eligibility_stub)
    headers = {**HEADERS_MEMBER, "Idempotency-Key": "key-abc-001"}
    r1 = client.post(f"/api/mini/academy/sessions/{SESSION_OPEN}/enrollments",
                     json=MEMBER_BODY, headers=headers)
    assert r1.status_code == 201
    first = r1.json()

    r2 = client.post(f"/api/mini/academy/sessions/{SESSION_OPEN}/enrollments",
                     json=MEMBER_BODY, headers=headers)
    assert r2.status_code == 201
    second = r2.json()

    # 返回第一次的结果（响应体一致，meta 标记 replayed）
    assert second["data"] == first["data"]
    assert second["meta"]["replayed"] is True
    assert first["meta"]["replayed"] is False

    # AC2: 同一 Idempotency-Key 请求两次只产生一条报名与一条扣减
    enrollments = api_session.scalars(select(AcadEnrollment)).all()
    assert len(enrollments) == 1
    assert len(entitlement_stub.active_deductions(MEMBER_A)) == 1
    assert len(registrations_stub.calls) == 1  # 活动模块也只调了一次
    # 幂等存储行恰一条，响应快照与第一次一致
    idem = api_session.scalars(select(AcadEnrollmentIdempotency)).all()
    assert len(idem) == 1
    assert idem[0].response_body == first["data"]


def test_idempotency_key_reuse_with_different_request_conflict(client, eligibility_stub):
    _seed(eligibility_stub)
    headers = {**HEADERS_MEMBER, "Idempotency-Key": "key-reuse-001"}
    r1 = client.post(f"/api/mini/academy/sessions/{SESSION_OPEN}/enrollments",
                     json=MEMBER_BODY, headers=headers)
    assert r1.status_code == 201
    r2 = client.post(f"/api/mini/academy/sessions/{SESSION_OPEN}/enrollments",
                     json={"contact_id": "contact-9999"}, headers=headers)
    assert r2.status_code == 409
    body = r2.json()
    assert body["code"] == 40900
    assert "different request" in body["message"]


def test_failed_attempt_releases_idempotency_key(client, eligibility_stub, entitlement_stub,
                                                 registrations_stub, api_session):
    """失败事务连 key 一起回滚：同 key 重试可以成功（B9 语义）。"""
    _seed(eligibility_stub)
    registrations_stub.fail_with(500)
    headers = {**HEADERS_MEMBER, "Idempotency-Key": "key-retry-001"}
    r1 = client.post(f"/api/mini/academy/sessions/{SESSION_OPEN}/enrollments",
                     json=MEMBER_BODY, headers=headers)
    assert r1.status_code == 502
    keys = api_session.scalars(select(AcadEnrollmentIdempotency)).all()
    assert keys == []  # 失败不留 key

    r2 = client.post(f"/api/mini/academy/sessions/{SESSION_OPEN}/enrollments",
                     json=MEMBER_BODY, headers=headers)
    assert r2.status_code == 201, r2.text
    assert r2.json()["meta"]["replayed"] is False
    assert len(api_session.scalars(select(AcadEnrollment)).all()) == 1


# ---------------------------------------------------------------------------
# 候补与转正（AC3 / B10）
# ---------------------------------------------------------------------------
def test_waitlist_no_deduction_and_promotion_deducts(client, eligibility_stub, entitlement_stub,
                                                     registrations_stub, publisher_stub,
                                                     api_session):
    _seed(eligibility_stub)
    registrations_stub.next_state = "waitlisted"
    r1 = client.post(f"/api/mini/academy/sessions/{SESSION_WAIT}/enrollments",
                     json=MEMBER_BODY, headers=HEADERS_MEMBER)
    assert r1.status_code == 201, r1.text
    data = r1.json()["data"]
    assert data["registration_state"] == "waitlisted"
    # 候补不扣权益（账户余额始终 8）
    assert data["entitlement_remaining"] == 8
    assert entitlement_stub.calls == []

    row = api_session.scalars(select(AcadEnrollment)).one()
    assert row.registration_state == "waitlisted"
    assert row.status == "waitlisted"
    assert row.entitlement_deducted is False
    # 候补会员没有 enrolled 学习记录
    assert api_session.scalars(select(AcadLearningRecord)).all() == []

    # registration.promoted 事件 -> 扣 1 门 + 状态转正 + 补写学习记录
    payload = {"event_type": "registration.promoted",
               "data": {"registration_id": row.registration_id}}
    r2 = client.post("/api/internal/academy/listeners/registration-promoted",
                     json=payload, headers=HEADERS_STAFF)
    assert r2.status_code == 200, r2.text
    pdata = r2.json()["data"]
    assert pdata["promoted"] is True
    assert pdata["registration_state"] == "registered"
    assert pdata["entitlement_remaining"] == 7

    assert len(entitlement_stub.active_deductions(MEMBER_A)) == 1
    refreshed = api_session.scalars(select(AcadEnrollment)).one()
    assert refreshed.registration_state == "registered"
    assert refreshed.status == "enrolled"
    assert refreshed.entitlement_deducted is True
    assert refreshed.promoted_at is not None
    record = api_session.scalars(select(AcadLearningRecord)).one()
    assert record.status == "enrolled"
    assert record.enrollment_id == refreshed.id


def test_promotion_event_replay_is_idempotent(client, eligibility_stub, entitlement_stub,
                                              registrations_stub, api_session):
    """重放同一 promoted 事件：不重复扣减（H7）。"""
    _seed(eligibility_stub)
    registrations_stub.next_state = "waitlisted"
    r1 = client.post(f"/api/mini/academy/sessions/{SESSION_WAIT}/enrollments",
                     json=MEMBER_BODY, headers=HEADERS_MEMBER)
    assert r1.status_code == 201
    row = api_session.scalars(select(AcadEnrollment)).one()
    payload = {"event_type": "registration.promoted",
               "data": {"registration_id": row.registration_id}}
    r2 = client.post("/api/internal/academy/listeners/registration-promoted",
                     json=payload, headers=HEADERS_STAFF)
    assert r2.status_code == 200
    r3 = client.post("/api/internal/academy/listeners/registration-promoted",
                     json=payload, headers=HEADERS_STAFF)
    assert r3.status_code == 200
    assert r3.json()["data"]["promoted"] is False  # no-op
    # 仍然只有一次扣减、一条学习记录
    assert len(entitlement_stub.active_deductions(MEMBER_A)) == 1
    assert len(api_session.scalars(select(AcadLearningRecord)).all()) == 1


def test_promotion_non_member_no_deduction(client, eligibility_stub, entitlement_stub,
                                           registrations_stub, api_session):
    """非会员候补转正：状态转正但不扣权益（无权益账户）。"""
    _seed(eligibility_stub)
    registrations_stub.next_state = "waitlisted"
    body = {"non_member": {"name": "Zhao Min", "phone": "13900002222", "consent": True}}
    r1 = client.post(f"/api/mini/academy/sessions/{SESSION_WAIT}/enrollments",
                     json=body, headers=HEADERS_MEMBER)
    assert r1.status_code == 201
    row = api_session.scalars(select(AcadEnrollment)).one()
    payload = {"event_type": "registration.promoted",
               "data": {"registration_id": row.registration_id}}
    r2 = client.post("/api/internal/academy/listeners/registration-promoted",
                     json=payload, headers=HEADERS_STAFF)
    assert r2.status_code == 200
    assert r2.json()["data"]["registration_state"] == "registered"
    assert r2.json()["data"]["entitlement_remaining"] is None
    assert entitlement_stub.calls == []


def test_promotion_unknown_registration_404(client, eligibility_stub):
    _seed(eligibility_stub)
    payload = {"event_type": "registration.promoted",
               "data": {"registration_id": "reg-unknown-999"}}
    r = client.post("/api/internal/academy/listeners/registration-promoted",
                    json=payload, headers=HEADERS_STAFF)
    assert r.status_code == 404
    assert r.json()["code"] == 40400


def test_promotion_free_mode_state_only(client, eligibility_stub, entitlement_stub,
                                        registrations_stub, api_session):
    """fee_mode != entitlement 的候补转正：只转状态，不扣权益。"""
    _seed(eligibility_stub)
    registrations_stub.next_state = "waitlisted"
    r1 = client.post(f"/api/mini/academy/sessions/{SESSION_OPEN.replace('0001', '0005')}/enrollments",
                     json=MEMBER_BODY, headers=HEADERS_MEMBER)
    assert r1.status_code == 201
    row = api_session.scalars(select(AcadEnrollment)).one()
    payload = {"event_type": "registration.promoted",
               "data": {"registration_id": row.registration_id}}
    r2 = client.post("/api/internal/academy/listeners/registration-promoted",
                     json=payload, headers=HEADERS_STAFF)
    assert r2.status_code == 200
    assert r2.json()["data"]["registration_state"] == "registered"
    assert entitlement_stub.calls == []
    record = api_session.scalars(select(AcadLearningRecord)).one()
    assert record.status == "enrolled"


# ---------------------------------------------------------------------------
# pending_review（工单状态集第三种）
# ---------------------------------------------------------------------------
def test_pending_review_state_no_learning_record(client, eligibility_stub, entitlement_stub,
                                                 registrations_stub, api_session):
    _seed(eligibility_stub)
    registrations_stub.next_state = "pending_review"
    r1 = client.post(f"/api/mini/academy/sessions/{SESSION_OPEN.replace('0001', '0004')}/enrollments",
                     json=MEMBER_BODY, headers=HEADERS_MEMBER)
    assert r1.status_code == 201, r1.text
    data = r1.json()["data"]
    assert data["registration_state"] == "pending_review"
    row = api_session.scalars(select(AcadEnrollment)).one()
    assert row.status == "pending_review"
    # 审核中不写 enrolled 学习记录（解释见 README §7）
    assert api_session.scalars(select(AcadLearningRecord)).all() == []
    # 审核中的报名按工单步骤②已扣（非候补），remaining 报扣后余额
    assert len(entitlement_stub.active_deductions(MEMBER_A)) == 1
    assert data["entitlement_remaining"] == 7


def test_insufficient_entitlement_409(client, eligibility_stub, entitlement_stub):
    """权益不足：扣减失败 409 40901（H3，README §7 解释）。"""
    _seed(eligibility_stub)
    r = client.post(f"/api/mini/academy/sessions/{SESSION_OPEN}/enrollments",
                    json=MEMBER_BODY, headers=HEADERS_MEMBER_B)
    assert r.status_code == 409
    body = r.json()
    assert body["code"] == 40901
    assert body["data"]["reason"] == "entitlement_insufficient"
    assert body["data"]["entitlement_remaining"] == 0


def test_read_helper_unknown_enrollment_404(client):
    r = client.get(f"/api/mini/academy/enrollments/{uuid.uuid4()}", headers=HEADERS_STAFF)
    assert r.status_code == 404


@pytest.mark.parametrize("with_key", [True, False], ids=["same-key", "no-key"])
def test_concurrent_enrollment_serializes_before_external_side_effects(
    with_key, client, eligibility_stub, entitlement_stub, registrations_stub, publisher_stub,
    pg_engine,
):
    """Concurrent duplicate identity produces at most one external side-effect set."""
    from fastapi.testclient import TestClient

    from app import dependencies as app_deps
    from app.eligibility.interface import SessionSignupInfo
    from app.main import app

    maker = sessionmaker(bind=pg_engine, autoflush=False, expire_on_commit=False, future=True)
    org_id = f"org-concurrent-{uuid.uuid4()}"
    user_id = f"member-concurrent-{uuid.uuid4()}"
    session_id = str(uuid.uuid4())
    eligibility_stub.set_session(SessionSignupInfo(
        session_id=session_id, course_id=None, event_id="evt-concurrent",
        signup_state="can_signup", fee_mode="entitlement", audience="public",
    ))
    entitlement_stub.add_account(user_id, 8)
    headers = {
        "X-Org-Id": org_id, "X-Site-Id": "site-concurrent", "X-User-Id": user_id,
        "X-User-Role": "member",
    }
    if with_key:
        headers["Idempotency-Key"] = f"key-{uuid.uuid4()}"

    def independent_session():
        db = maker()
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    previous = app.dependency_overrides.get(app_deps.get_session)
    app.dependency_overrides[app_deps.get_session] = independent_session
    barrier = Barrier(2)

    def send_request():
        with TestClient(app) as concurrent_client:
            barrier.wait(timeout=10)
            return concurrent_client.post(
                f"/api/mini/academy/sessions/{session_id}/enrollments",
                json=MEMBER_BODY, headers=headers,
            )

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda _: send_request(), range(2)))
        if with_key:
            assert [response.status_code for response in responses] == [201, 201]
            assert responses[0].json()["data"] == responses[1].json()["data"]
            assert sorted(response.json()["meta"]["replayed"] for response in responses) == [False, True]
        else:
            assert sorted(response.status_code for response in responses) == [201, 409]
        assert len(entitlement_stub.active_deductions(user_id)) == 1
        assert len([call for call in entitlement_stub.calls if call["member_user_id"] == user_id]) == 1
        assert len(registrations_stub.calls) == 1

        with maker() as check_db:
            assert len(check_db.scalars(select(AcadEnrollment).where(
                AcadEnrollment.org_id == org_id
            )).all()) == 1
            assert len(check_db.scalars(select(AcadEnrollmentIdempotency).where(
                AcadEnrollmentIdempotency.org_id == org_id
            )).all()) == int(with_key)
    finally:
        if previous is None:
            app.dependency_overrides.pop(app_deps.get_session, None)
        else:
            app.dependency_overrides[app_deps.get_session] = previous
        with maker.begin() as cleanup:
            enrollment_ids = select(AcadEnrollment.id).where(AcadEnrollment.org_id == org_id)
            cleanup.execute(delete(AcademyEventOutbox).where(
                AcademyEventOutbox.enrollment_id.in_(enrollment_ids)
            ))
            cleanup.execute(delete(AcadLearningRecord).where(
                AcadLearningRecord.enrollment_id.in_(enrollment_ids)
            ))
            cleanup.execute(delete(AcadEnrollmentIdempotency).where(
                AcadEnrollmentIdempotency.enrollment_id.in_(enrollment_ids)
            ))
            cleanup.execute(delete(AcadEnrollment).where(AcadEnrollment.org_id == org_id))
