"""Boundary tests (9.2b 八类边界里适用于本单的全部场景).

①正常路径 ②空输入/空数据 ③上限 ④格式/类型 ⑤引用对象无效 ⑥调用者身份
⑦重复/并发/幂等 ⑧依赖失败回滚 — 编号写在每条测试的注释里。
"""
import uuid

from sqlalchemy import select

from app.models.business import AcadEnrollment
from tests.conftest import (
    HEADERS_MEMBER,
    HEADERS_MEMBER_W,
    ORG,
    SESSION_OPEN,
    SESSION_WAIT,
    SITE_EAST,
    seed_sessions,
)

MEMBER_BODY = {"contact_id": "contact-1001"}


# ---------------------------------------------------------------------------
# ②空输入 / ⑥调用者身份
# ---------------------------------------------------------------------------
def test_missing_identity_headers_422(client, eligibility_stub):
    seed_sessions(eligibility_stub)
    r = client.post(f"/api/mini/academy/sessions/{SESSION_OPEN}/enrollments",
                    json=MEMBER_BODY)  # no X-Org-Id / X-User-Id
    assert r.status_code == 422
    assert r.json()["code"] == 42200


def test_empty_body_422(client, eligibility_stub):
    seed_sessions(eligibility_stub)
    r = client.post(f"/api/mini/academy/sessions/{SESSION_OPEN}/enrollments",
                    json={}, headers=HEADERS_MEMBER)
    assert r.status_code == 422
    assert r.json()["code"] == 42200


def test_unknown_session_404(client, eligibility_stub):
    seed_sessions(eligibility_stub)
    r = client.post(f"/api/mini/academy/sessions/{uuid.uuid4()}/enrollments",
                    json=MEMBER_BODY, headers=HEADERS_MEMBER)
    assert r.status_code == 404
    assert r.json()["code"] == 40400


# ---------------------------------------------------------------------------
# ④格式/类型：contact_id 与非会员授权信息互斥
# ---------------------------------------------------------------------------
def test_both_member_and_non_member_identity_422(client, eligibility_stub):
    seed_sessions(eligibility_stub)
    body = {"contact_id": "contact-1001",
            "non_member": {"name": "Lin Hai", "phone": "13800001111", "consent": True}}
    r = client.post(f"/api/mini/academy/sessions/{SESSION_OPEN}/enrollments",
                    json=body, headers=HEADERS_MEMBER)
    assert r.status_code == 422
    assert r.json()["code"] == 42200


def test_neither_identity_422(client, eligibility_stub):
    seed_sessions(eligibility_stub)
    r = client.post(f"/api/mini/academy/sessions/{SESSION_OPEN}/enrollments",
                    json={"note": "nothing usable"}, headers=HEADERS_MEMBER)
    assert r.status_code == 422


def test_non_member_without_consent_422(client, eligibility_stub):
    seed_sessions(eligibility_stub)
    body = {"non_member": {"name": "Lin Hai", "phone": "13800001111", "consent": False}}
    r = client.post(f"/api/mini/academy/sessions/{SESSION_OPEN}/enrollments",
                    json=body, headers=HEADERS_MEMBER)
    assert r.status_code == 422


def test_non_member_missing_phone_422(client, eligibility_stub):
    seed_sessions(eligibility_stub)
    body = {"non_member": {"name": "Lin Hai", "consent": True}}
    r = client.post(f"/api/mini/academy/sessions/{SESSION_OPEN}/enrollments",
                    json=body, headers=HEADERS_MEMBER)
    assert r.status_code == 422


def test_empty_idempotency_key_treated_as_absent(client, eligibility_stub, api_session):
    """空串 Idempotency-Key 按无 key 处理（H4，README §7）。"""
    seed_sessions(eligibility_stub)
    r = client.post(f"/api/mini/academy/sessions/{SESSION_OPEN}/enrollments",
                    json=MEMBER_BODY, headers={**HEADERS_MEMBER, "Idempotency-Key": ""})
    assert r.status_code == 201
    assert r.json()["meta"]["replayed"] is False
    row = api_session.scalars(select(AcadEnrollment)).one()
    assert row.idempotency_key is None


# ---------------------------------------------------------------------------
# ④格式：监听器收到错误事件类型
# ---------------------------------------------------------------------------
def test_listener_rejects_wrong_event_type(client, eligibility_stub):
    seed_sessions(eligibility_stub)
    r = client.post("/api/internal/academy/listeners/registration-promoted",
                    json={"event_type": "registration.cancelled",
                          "data": {"registration_id": "reg-0001"}},
                    headers={"X-Org-Id": ORG, "X-Site-Id": SITE_EAST,
                             "X-User-Id": "user-academy-001",
                             "X-User-Role": "integration"})
    assert r.status_code == 422


def test_regular_member_cannot_call_promotion_listener(client, eligibility_stub,
                                                       entitlement_stub):
    seed_sessions(eligibility_stub)
    r = client.post(
        "/api/internal/academy/listeners/registration-promoted",
        json={"event_type": "registration.promoted",
              "data": {"registration_id": "reg-0001"}},
        headers={**HEADERS_MEMBER},
    )
    assert r.status_code == 403
    assert r.json()["code"] == 40300
    assert entitlement_stub.calls == []


# ---------------------------------------------------------------------------
# ③上限：其他不可报名状态 -> 409 + signup_state（AC4 的 closed 之外再测两个）
# ---------------------------------------------------------------------------
def test_not_started_state_409(client, eligibility_stub):
    from app.eligibility.interface import SessionSignupInfo
    sid = "6f0a3d1e-1111-4c2a-9a01-000000000010"
    eligibility_stub.set_session(SessionSignupInfo(
        session_id=sid, course_id=None, event_id="evt-9010",
        signup_state="not_started", fee_mode="entitlement", audience="public"))
    r = client.post(f"/api/mini/academy/sessions/{sid}/enrollments",
                    json=MEMBER_BODY, headers=HEADERS_MEMBER)
    assert r.status_code == 409
    assert r.json()["data"]["signup_state"] == "not_started"


def test_already_signed_up_state_409(client, eligibility_stub):
    from app.eligibility.interface import SessionSignupInfo
    sid = "6f0a3d1e-1111-4c2a-9a01-000000000011"
    eligibility_stub.set_session(SessionSignupInfo(
        session_id=sid, course_id=None, event_id="evt-9011",
        signup_state="already_signed_up", fee_mode="entitlement", audience="public"))
    r = client.post(f"/api/mini/academy/sessions/{sid}/enrollments",
                    json=MEMBER_BODY, headers=HEADERS_MEMBER)
    assert r.status_code == 409
    assert r.json()["data"]["signup_state"] == "already_signed_up"


# ---------------------------------------------------------------------------
# ⑦重复/并发：同会员同学期重复报名（不同 key）-> 409 already_signed_up
# ---------------------------------------------------------------------------
def test_duplicate_member_enrollment_conflict(client, eligibility_stub, entitlement_stub,
                                              registrations_stub, api_session):
    seed_sessions(eligibility_stub)
    r1 = client.post(f"/api/mini/academy/sessions/{SESSION_OPEN}/enrollments",
                     json=MEMBER_BODY, headers={**HEADERS_MEMBER, "Idempotency-Key": "k1"})
    assert r1.status_code == 201
    r2 = client.post(f"/api/mini/academy/sessions/{SESSION_OPEN}/enrollments",
                     json=MEMBER_BODY, headers={**HEADERS_MEMBER, "Idempotency-Key": "k2"})
    assert r2.status_code == 409
    body = r2.json()
    assert body["data"]["signup_state"] == "already_signed_up"
    # 第二次请求没有产生任何副作用
    assert len(api_session.scalars(select(AcadEnrollment)).all()) == 1
    assert len(entitlement_stub.active_deductions()) == 1
    assert len(registrations_stub.calls) == 1


def test_duplicate_non_member_enrollment_conflict(client, eligibility_stub):
    seed_sessions(eligibility_stub)
    body = {"non_member": {"name": "Zhao Min", "phone": "13900002222", "consent": True}}
    r1 = client.post(f"/api/mini/academy/sessions/{SESSION_OPEN}/enrollments",
                     json=body, headers=HEADERS_MEMBER)
    assert r1.status_code == 201
    r2 = client.post(f"/api/mini/academy/sessions/{SESSION_OPEN}/enrollments",
                     json=body, headers=HEADERS_MEMBER)
    assert r2.status_code == 409
    assert r2.json()["data"]["signup_state"] == "already_signed_up"


def test_org_isolation_same_session(client, eligibility_stub, entitlement_stub):
    """多租户隔离：另一个 org 的同 id 会员可以报同一课期（H7 对照组）。"""
    seed_sessions(eligibility_stub)
    r1 = client.post(f"/api/mini/academy/sessions/{SESSION_OPEN}/enrollments",
                     json=MEMBER_BODY, headers=HEADERS_MEMBER)
    assert r1.status_code == 201
    other_org = {"X-Org-Id": "org-other", "X-Site-Id": SITE_EAST,
                 "X-User-Id": "member-east-001"}
    r2 = client.post(f"/api/mini/academy/sessions/{SESSION_OPEN}/enrollments",
                     json=MEMBER_BODY, headers=other_org)
    assert r2.status_code == 201  # 不同 org 不冲突


def test_site_isolation_entitlement_accounts(client, eligibility_stub, entitlement_stub):
    """权益账户按会员身份计：西site会员用自己的账户余额。"""
    seed_sessions(eligibility_stub)
    r = client.post(f"/api/mini/academy/sessions/{SESSION_WAIT}/enrollments",
                    json=MEMBER_BODY, headers=HEADERS_MEMBER_W)
    assert r.status_code == 201
    assert r.json()["data"]["entitlement_remaining"] == 3  # MEMBER_W 账户 3（候补未扣）


def test_other_site_cannot_read_or_promote_enrollment(
    client, eligibility_stub, entitlement_stub, registrations_stub, api_session
):
    """Same-org callers from another site cannot read or promote this enrollment."""
    seed_sessions(eligibility_stub)
    registrations_stub.next_state = "waitlisted"
    created = client.post(f"/api/mini/academy/sessions/{SESSION_WAIT}/enrollments",
                         json=MEMBER_BODY, headers=HEADERS_MEMBER)
    assert created.status_code == 201
    row = api_session.scalars(select(AcadEnrollment)).one()

    read_other_site = client.get(
        f"/api/mini/academy/enrollments/{row.id}", headers=HEADERS_MEMBER_W
    )
    assert read_other_site.status_code == 404

    promotion = client.post(
        "/api/internal/academy/listeners/registration-promoted",
        json={"event_type": "registration.promoted",
              "data": {"registration_id": row.registration_id}},
        headers={**HEADERS_MEMBER_W, "X-User-Role": "integration"},
    )
    assert promotion.status_code == 404
    assert row.registration_state == "waitlisted"
    assert entitlement_stub.calls == []


# ---------------------------------------------------------------------------
# ⑧依赖失败：资格服务不可用（stub 抛一般异常）-> 500（不吞异常）
# ---------------------------------------------------------------------------
def test_eligibility_service_crash_surfaces_as_500(client, eligibility_stub):
    """未分类的下游异常不吞掉也不伪装：FastAPI 500。真实接入时给 eligibility
    client 定义明确的错误类型（README §7）。用 raise_server_exceptions=False
    的独立 TestClient 观察真实状态码（默认 TestClient 会把异常抛给测试）。"""
    from fastapi.testclient import TestClient
    from app.main import app

    seed_sessions(eligibility_stub)
    eligibility_stub.get_signup_info = lambda sid: (_ for _ in ()).throw(
        RuntimeError("eligibility service crashed"))
    raw = TestClient(app, raise_server_exceptions=False)
    r = raw.post(f"/api/mini/academy/sessions/{SESSION_OPEN}/enrollments",
                 json=MEMBER_BODY, headers=HEADERS_MEMBER)
    assert r.status_code == 500
