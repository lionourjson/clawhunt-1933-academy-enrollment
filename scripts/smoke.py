"""End-to-end smoke run against a live uvicorn (real PostgreSQL 16).

Usage:
    .venv/Scripts/python.exe scripts/smoke.py http://127.0.0.1:8371

The server uses the in-process stubs (work order: 活动模块先用 mock), whose
constructors seed FICTIONAL demo data:
- eligibility sessions  7f0a3d1e-2222-4c2a-9a01-0000000000a1 (can_signup,
  entitlement) …0a2 (waitlist_available) …0a3 (closed) …0a4 (review)
  …0a5 (fee_mode=none);
- entitlement accounts  member-east-001: 8 / member-east-002: 0 /
  member-west-001: 3.

Run on a FRESH database (the verify script drop/creates + alembic-upgrades
before each round): enrollments have a unique constraint per member+session,
so a second run on the same database would hit 409 by design.

Database checks use a read-only psycopg connection (APP_DATABASE_URL).
"""
import json
import os
import sys
import urllib.error
import urllib.request

import psycopg

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8371"
DB_URL = os.environ.get(
    "APP_DATABASE_URL", "postgresql+psycopg://postgres@127.0.0.1:5432/academy_enrollments"
)
# psycopg accepts postgresql:// URLs directly
PSYCOPG_URL = DB_URL.replace("postgresql+psycopg://", "postgresql://")

ORG = "org-demo"
S_OPEN = "7f0a3d1e-2222-4c2a-9a01-0000000000a1"
S_WAIT = "7f0a3d1e-2222-4c2a-9a01-0000000000a2"
S_CLOSED = "7f0a3d1e-2222-4c2a-9a01-0000000000a3"
MEMBER_A = "member-east-001"
MEMBER_B = "member-east-002"

RESULTS: list[tuple[bool, str]] = []


def call(method: str, path: str, headers: dict | None = None, body: dict | None = None):
    req = urllib.request.Request(
        BASE + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())


def db_rows(sql: str, params=()):
    with psycopg.connect(PSYCOPG_URL) as conn:
        cur = conn.execute(sql, params)
        return cur.fetchall()


def step(n: int, ok: bool, label: str, detail: str = "") -> None:
    RESULTS.append((ok, label))
    print(f"{'PASS' if ok else 'FAIL'} {n:>2}. {label}" + (f" | {detail}" if detail else ""))


def identity(user: str, org: str = ORG, site: str = "site-east",
             role: str = "member") -> dict:
    return {"X-Org-Id": org, "X-Site-Id": site, "X-User-Id": user,
            "X-User-Role": role}


def main() -> int:
    n = 0
    # 1. healthz
    n += 1
    st, body = call("GET", "/healthz")
    step(n, st == 200 and body.get("ok") is True, "GET /healthz -> ok",
         f"status={st} body={body}")

    # 2. member entitlement enrollment (H1 normal path)
    n += 1
    st, body = call("POST", f"/api/mini/academy/sessions/{S_OPEN}/enrollments",
                    headers={**identity(MEMBER_A), "Idempotency-Key": "smoke-key-1"},
                    body={"contact_id": "contact-1001"})
    data = body.get("data", {})
    ok = (st == 201 and data.get("registration_state") == "registered"
          and data.get("entitlement_remaining") == 7)
    step(n, ok, "POST enroll member-east-001 (entitlement) -> 201 registered, remaining=7",
         f"status={st} body={json.dumps(body, ensure_ascii=False)}")
    enrollment_id = data.get("enrollment_id", "")

    # 3. DB row + learning record
    n += 1
    rows = db_rows(
        "select registration_state, status, entitlement_deducted, is_member, source "
        "from acad_enrollments where id = %s", (enrollment_id,))
    rec = db_rows("select count(*) from acad_learning_records where enrollment_id = %s",
                  (enrollment_id,))
    ok = (len(rows) == 1 and rows[0] == ("registered", "enrolled", True, True, "academy")
          and rec[0][0] == 1)
    step(n, ok, "DB: enrollment row registered/enrolled/deducted + 1 learning record",
         f"row={rows} records={rec[0][0]}")

    # 4. Idempotent replay
    n += 1
    st, body = call("POST", f"/api/mini/academy/sessions/{S_OPEN}/enrollments",
                    headers={**identity(MEMBER_A), "Idempotency-Key": "smoke-key-1"},
                    body={"contact_id": "contact-1001"})
    ok = (st == 201 and body.get("data", {}).get("enrollment_id") == enrollment_id
          and body.get("meta", {}).get("replayed") is True)
    step(n, ok, "POST replay same Idempotency-Key -> first result, replayed=true",
         f"status={st} enrollment_id={body.get('data', {}).get('enrollment_id')} "
         f"replayed={body.get('meta', {}).get('replayed')}")

    # 5. DB: still one enrollment / one idempotency row (AC2)
    n += 1
    cnt = db_rows("select count(*) from acad_enrollments where org_id=%s", (ORG,))[0][0]
    idem = db_rows("select count(*) from acad_enrollment_idempotency where org_id=%s",
                   (ORG,))[0][0]
    ok = cnt == 1 and idem == 1
    step(n, ok, "DB: same key twice -> 1 enrollment + 1 idempotency row (AC2)",
         f"enrollments={cnt} idempotency={idem}")

    # 6. non-member enrollment (authorization info; no entitlement account)
    n += 1
    st, body = call("POST", f"/api/mini/academy/sessions/{S_OPEN}/enrollments",
                    headers=identity(MEMBER_A),
                    body={"non_member": {"name": "Lin Hai", "phone": "13800001111",
                                         "consent": True}})
    ok = (st == 201 and body.get("data", {}).get("entitlement_remaining") is None
          and body.get("data", {}).get("registration_state") == "registered")
    step(n, ok, "POST enroll non-member (authorization info) -> 201, remaining=null",
         f"status={st} body={json.dumps(body, ensure_ascii=False)}")
    non_member_id = body.get("data", {}).get("enrollment_id", "")

    # 7. closed -> 409 + signup_state (AC4)
    n += 1
    st, body = call("POST", f"/api/mini/academy/sessions/{S_CLOSED}/enrollments",
                    headers=identity(MEMBER_A), body={"contact_id": "contact-1001"})
    ok = st == 409 and body.get("data") == {"signup_state": "closed"}
    step(n, ok, "POST closed session -> 409 signup_state=closed (AC4)",
         f"status={st} body={json.dumps(body, ensure_ascii=False)}")

    # 8. entitlement insufficient -> 409 40901
    n += 1
    st, body = call("POST", f"/api/mini/academy/sessions/{S_OPEN}/enrollments",
                    headers=identity(MEMBER_B), body={"contact_id": "contact-2002"})
    ok = (st == 409 and body.get("code") == 40901
          and body.get("data", {}).get("reason") == "entitlement_insufficient")
    step(n, ok, "POST member with 0 slots -> 409 40901 entitlement_insufficient",
         f"status={st} body={json.dumps(body, ensure_ascii=False)}")

    # 9. both identities -> 422
    n += 1
    st, body = call("POST", f"/api/mini/academy/sessions/{S_OPEN}/enrollments",
                    headers=identity(MEMBER_A),
                    body={"contact_id": "contact-1001",
                          "non_member": {"name": "Lin Hai", "phone": "13800001111",
                                         "consent": True}})
    ok = st == 422 and body.get("code") == 42200
    step(n, ok, "POST contact_id + non_member both -> 422 42200", f"status={st} code={body.get('code')}")

    # 10. missing identity headers -> 422
    n += 1
    st, body = call("POST", f"/api/mini/academy/sessions/{S_OPEN}/enrollments",
                    body={"contact_id": "contact-1001"})
    ok = st == 422 and body.get("code") == 42200
    step(n, ok, "POST without identity headers -> 422 42200", f"status={st} code={body.get('code')}")

    # 11. unknown session -> 404
    n += 1
    st, body = call("POST", "/api/mini/academy/sessions/00000000-0000-0000-0000-00000000dead/enrollments",
                    headers=identity(MEMBER_A), body={"contact_id": "contact-1001"})
    ok = st == 404 and body.get("code") == 40400
    step(n, ok, "POST unknown session -> 404 40400", f"status={st} code={body.get('code')}")

    # 12. duplicate member enrollment (different key) -> 409 already_signed_up
    n += 1
    st, body = call("POST", f"/api/mini/academy/sessions/{S_OPEN}/enrollments",
                    headers={**identity(MEMBER_A), "Idempotency-Key": "smoke-key-2"},
                    body={"contact_id": "contact-1001"})
    ok = (st == 409 and body.get("data", {}).get("signup_state") == "already_signed_up")
    step(n, ok, "POST duplicate member (new key) -> 409 already_signed_up",
         f"status={st} body={json.dumps(body, ensure_ascii=False)}")

    # 13. waitlist enrollment: no deduction (AC3 first half).
    # member-east-001 already spent 1 slot in step 2, so the account balance is
    # 7 and must STAY 7 through the waitlist enrollment (no additional deduct).
    n += 1
    st, body = call("POST", f"/api/mini/academy/sessions/{S_WAIT}/enrollments",
                    headers=identity(MEMBER_A), body={"contact_id": "contact-1001"})
    ok = (st == 201 and body.get("data", {}).get("registration_state") == "waitlisted"
          and body.get("data", {}).get("entitlement_remaining") == 7)
    wait_enrollment = body.get("data", {}).get("enrollment_id", "")
    deduct_flag = db_rows("select entitlement_deducted from acad_enrollments where id=%s",
                          (wait_enrollment,))[0][0] if wait_enrollment else None
    step(n, ok and deduct_flag is False,
         "POST waitlist session -> 201 waitlisted, remaining stays 7, DB not deducted",
         f"status={st} remaining={body.get('data', {}).get('entitlement_remaining')} "
         f"db_deducted={deduct_flag}")

    # 14. registration.promoted -> deduct 1 + registered (AC3 second half)
    n += 1
    reg = db_rows("select registration_id from acad_enrollments where id=%s",
                  (wait_enrollment,))[0][0]
    st, body = call("POST", "/api/internal/academy/listeners/registration-promoted",
                    headers=identity("user-academy-001", role="integration"),
                    body={"event_type": "registration.promoted", "data": {"registration_id": reg}})
    ok = (st == 200 and body.get("data", {}).get("promoted") is True
          and body.get("data", {}).get("registration_state") == "registered"
          and body.get("data", {}).get("entitlement_remaining") == 6)
    step(n, ok, "POST registration.promoted -> promoted, deduct 1 (remaining 7->6)",
         f"status={st} body={json.dumps(body, ensure_ascii=False)}")

    # 15. promotion replay: idempotent no-op
    n += 1
    st, body = call("POST", "/api/internal/academy/listeners/registration-promoted",
                    headers=identity("user-academy-001", role="integration"),
                    body={"event_type": "registration.promoted", "data": {"registration_id": reg}})
    recs = db_rows("select count(*) from acad_learning_records")[0][0]
    ok = st == 200 and body.get("data", {}).get("promoted") is False and recs == 2
    step(n, ok, "POST promoted replay -> no-op promoted=false, records still 2",
         f"status={st} promoted={body.get('data', {}).get('promoted')} records={recs}")

    # 16. wrong event type -> 422
    n += 1
    st, body = call("POST", "/api/internal/academy/listeners/registration-promoted",
                    headers=identity("user-academy-001", role="integration"),
                    body={"event_type": "registration.cancelled",
                          "data": {"registration_id": reg}})
    ok = st == 422 and body.get("code") == 42200
    step(n, ok, "POST wrong event_type -> 422 42200", f"status={st} code={body.get('code')}")

    # 17. unknown registration on listener -> 404
    n += 1
    st, body = call("POST", "/api/internal/academy/listeners/registration-promoted",
                    headers=identity("user-academy-001", role="integration"),
                    body={"event_type": "registration.promoted",
                          "data": {"registration_id": "reg-unknown-999"}})
    ok = st == 404 and body.get("code") == 40400
    step(n, ok, "POST promoted unknown registration -> 404 40400",
         f"status={st} code={body.get('code')}")

    # 18. read helper
    n += 1
    st, body = call("GET", f"/api/mini/academy/enrollments/{enrollment_id}",
                    headers=identity(MEMBER_A))
    ok = (st == 200 and body.get("data", {}).get("enrollment_id") == enrollment_id
          and body.get("data", {}).get("registration_state") == "registered")
    step(n, ok, "GET /api/mini/academy/enrollments/{id} -> 200 projection",
         f"status={st} state={body.get('data', {}).get('registration_state')}")

    # 19. DB census: outbox == enrollments (3), learning records == 2
    n += 1
    enr = db_rows("select count(*) from acad_enrollments")[0][0]
    outbox = db_rows("select count(*) from academy_event_outbox")[0][0]
    ev_types = [r[0] for r in db_rows("select distinct event_type from academy_event_outbox")]
    recs = db_rows("select count(*) from acad_learning_records")[0][0]
    non_member_row = db_rows(
        "select is_member, non_member_name, non_member_phone from acad_enrollments where id=%s",
        (non_member_id,))
    ok = (enr == 3 and outbox == 3 and ev_types == ["academy.enrollment.created"]
          and recs == 2 and non_member_row == [(False, "Lin Hai", "13800001111")])
    step(n, ok, "DB census: 3 enrollments, 3 outbox academy.enrollment.created, 2 records",
         f"enrollments={enr} outbox={outbox} types={ev_types} records={recs} "
         f"non_member_row={non_member_row}")

    passed = sum(1 for ok, _ in RESULTS if ok)
    print(f"\nSMOKE {'OK' if passed == len(RESULTS) else 'FAILED'}: "
          f"{passed}/{len(RESULTS)} steps passed")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
