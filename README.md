# Mini-program Offline-Course Enrollment API (order #1933)

Member Space Platform · Stage VI "Academy v1" · work order **【S6-ACAD-020】会员空间平台 · 小程序线下课报名接口（封装活动报名）**.

`POST /api/mini/academy/sessions/{sid}/enrollments` — the full enrollment flow: signup-eligibility check → entitlement deduction → activity-module registration → `acad_enrollments` row → member learning record → `academy.enrollment.created` event. Plus `Idempotency-Key` replay, deduction rollback when the activity module fails (AC1), and the waitlist-promotion listener (`registration.promoted` → deduct 1 slot).

Backend: Python 3.14.3 / FastAPI / SQLAlchemy 2 / Alembic / PostgreSQL 16.10. The integration suite uses PostgreSQL; `tests/test_offline_sqlite.py` also verifies the real enrollment service with SQLite and no database server. All configuration is read from environment variables (`.env.example`). This order has **no money fields** — `fee_mode=entitlement` counts benefit slots, not money, so the 「金额以分存整数」 rule has no carrier here (stated per the work-order convention).

All data in this repository is **fictional** (course sessions, companies, people, phone numbers are invented; no real personal or business information; no customer names appear).

---

## 1. Acceptance criteria — item-by-item mapping

Quoted verbatim from the work order (Chinese original).

### AC1 「活动模块 mock 返回失败时，权益流水中没有残留扣减（测试通过）」

- **Implementation**: `app/enrollment/service.py` `enroll` — step ② `_maybe_deduct` calls `StubEntitlementClient.deduct` (ledger entry, member account −1); step ③ `_call_activity` raises `dependency_failed` (HTTP 502) on `RegistrationsError`; the failure path calls `entitlement.refund(deduction.deduction_id)` **before** re-raising, so the ledger entry is marked refunded and the account is restored. The enrollment transaction also rolls back (no enrollment row, no idempotency key survives a failed attempt).
- **Evidence**: `tests/test_acceptance.py::test_ac1_activity_failure_refunds_deduction` asserts the entitlement call sequence is exactly `[deduct, refund]`, `active_deductions()` is empty, `remaining(member-east-001) == 8` (restored), the HTTP answer is `502 code=50200`, and the `acad_enrollments` table is empty afterwards. `tests/test_enrollment_flow.py::test_failed_attempt_releases_idempotency_key` adds the retry side of the rollback: after the 502 the idempotency row is gone, and the same key succeeds on retry with `replayed=false`. (The smoke run does not inject an activity-module failure — the stub is in-process and cannot be told to fail over HTTP — so the rollback evidence lives in these two tests, both against real PostgreSQL.)
- **Test**: passed (§4 — 38 passed, including offline SQLite concurrency).

### AC2 「同一 Idempotency-Key 请求两次只产生一条报名与一条扣减（测试通过）」

- **Implementation**: `Idempotency-Key` header → `app/enrollment/service.py` `_replay_idempotent` looks up `acad_enrollment_idempotency` by `(org_id, key)`; same fingerprint replays the stored first response (`meta.replayed=true`); different fingerprint → 409. The response snapshot is stored **in the same transaction** as the enrollment (`_store_idempotent` via a SAVEPOINT), so a rolled-back attempt takes its key with it and the client can retry with the same key.
- **Evidence**: `tests/test_enrollment_flow.py::test_idempotency_key_replay_returns_first_result` — two identical requests: same `enrollment_id`, `replayed=true` on the second, exactly 1 enrollment row, 1 active deduction, 1 activity-module call, 1 idempotency row whose `response_body` equals the first response. `tests/test_enrollment_flow.py::test_failed_attempt_releases_idempotency_key` proves the failure path frees the key. Smoke steps 4–5 show it live: `POST replay same Idempotency-Key -> first result, replayed=true` and `DB: same key twice -> 1 enrollment + 1 idempotency row (AC2) | enrollments=1 idempotency=1`.
- **Test**: passed (§4).

### AC3 「候补报名不扣权益；收到 registration.promoted 事件后扣 1 门（测试通过）」

- **Implementation**: eligibility `waitlist_available` → waitlist enrollment → **no deduction** (`_maybe_deduct` returns None for waitlist); the promotion listener `POST /api/internal/academy/listeners/registration-promoted` (`app/enrollment/service.py::handle_registration_promoted`) deducts 1 slot when `fee_mode=entitlement` and the member is promoted, flips `registration_state` to `registered` / `status` to `enrolled`, sets `promoted_at`, and writes the member learning record that was held back at waitlist time. Replayed events are a no-op (`promoted=false`, no double deduction).
- **Evidence**: `tests/test_acceptance.py::test_ac3_waitlist_no_deduction_promotion_deducts_one` — after enrollment `entitlement_stub.calls == []` and `remaining == 8`; after the promoted event exactly 1 ledger deduction with `quantity == 1` and `remaining == 7`. `tests/test_enrollment_flow.py::test_promotion_event_replay_is_idempotent` proves replay safety. Smoke steps 13–15: `POST waitlist session -> 201 waitlisted, remaining stays 7, DB not deducted | db_deducted=False`, then `POST registration.promoted -> promoted, deduct 1 (remaining 7->6)`, then `POST promoted replay -> no-op promoted=false, records still 2`.
- **Test**: passed (§4).

### AC4 「资格为 closed 时返回 409，响应体 signup_state=closed（测试通过）」

- **Implementation**: `app/enrollment/service.py::check_eligibility` — any eligibility state outside `{can_signup, waitlist_available}` raises `not_eligible(state)` → HTTP 409 `code 40900` with `data={"signup_state": <state>}` (AC4: closed). No deduction, no activity call, no row.
- **Evidence**: `tests/test_acceptance.py::test_ac4_closed_returns_409_with_signup_state` asserts `body["data"] == {"signup_state": "closed"}` and zero side effects; `tests/test_enrollment_boundaries.py` covers two more states (`not_started`, `already_signed_up`) with the same 409 mapping. Smoke step 7 live: `POST closed session -> 409 signup_state=closed (AC4) | status=409 body={"code": 40900, ..., "data": {"signup_state": "closed"}}`.
- **Test**: passed (§4).

## 2. 本单范围 — item-by-item mapping

From the work order's 【本单范围】/【交付物】/【依赖】 (Chinese original, sentence by sentence):

| # | Work-order sentence (original) | Where | Test |
|---|---|---|---|
| B1 | 实现 POST /api/mini/academy/sessions/{sid}/enrollments | `app/main.py` `enroll` route → `app/enrollment/service.py::enroll` | `tests/test_enrollment_flow.py` (whole flow) |
| B2 | ①调用报名资格校验服务，结果不是 can_signup 或 waitlist_available 时返回 409 与 signup_state | `app/eligibility/` (Protocol `SignupEligibilityClient` + stub), `check_eligibility` | `test_acceptance.py::test_ac4_*`, `test_enrollment_boundaries.py::test_not_started_state_409` / `test_already_signed_up_state_409` |
| B3 | ②非候补且 fee_mode=entitlement 时调用权益服务扣减 1 门 | `app/entitlement/` (Protocol + stub with ledger), `_maybe_deduct` | `test_enrollment_flow.py::test_member_entitlement_enrollment_full_flow` |
| B4 | ③调用活动模块 POST /api/internal/events/{event_id}/registrations（传 contact_id 或非会员授权信息，source=academy），得到 registration_id 与状态（registered、waitlisted、pending_review） | `app/registrations/` (Protocol + stub + http client), `_activity_payload` / `_call_activity`; payload asserts `source="academy"` + `contact_id` XOR `non_member` | `test_enrollment_flow.py::test_member_entitlement_enrollment_full_flow` (payload assertions), `::test_non_member_authorization_flow` |
| B5 | ④写 acad_enrollment | `app/models/business.py::AcadEnrollment`, `_persist_enrollment` | same flow test (row asserted field by field) |
| B6 | ⑤会员报名同时写一条 status=enrolled 的学习记录 | `app/models/business.py::AcadLearningRecord`, `_maybe_learning_record` (members whose registration_state=registered; waitlisted members get theirs from the promoted listener; pending_review writes nothing — interpretation in §7) | flow test asserts the record; `test_pending_review_state_no_learning_record`, `test_waitlist_no_deduction_and_promotion_deducts` |
| B7 | ⑥发出 academy.enrollment.created 事件（非会员由线索同步消费者处理） | `academy_event_outbox` row (same transaction) + `EventPublisher` stub; payload carries `is_member` so the lead-sync consumer can pick up non-member enrollments | flow test asserts outbox row + published event payload |
| B8 | 步骤③失败时回滚步骤②的扣减 | refund compensation in `enroll` failure path (AC1) | `test_acceptance.py::test_ac1_*` |
| B9 | 接口幂等：请求头 Idempotency-Key 相同的重复请求返回第一次的结果 | `acad_enrollment_idempotency` table + `_replay_idempotent` / `_store_idempotent` (AC2) | `test_idempotency_key_replay_returns_first_result`, `test_idempotency_key_reuse_with_different_request_conflict`, `test_failed_attempt_releases_idempotency_key` |
| B10 | 候补报名不扣权益，候补转正时再扣（监听活动模块 registration.promoted 事件） | `POST /api/internal/academy/listeners/registration-promoted` + `handle_registration_promoted` (AC3) | `test_ac3_*`, `test_promotion_event_replay_is_idempotent`, `test_promotion_non_member_no_deduction`, `test_promotion_free_mode_state_only`, `test_promotion_unknown_registration_404` |
| B11 | 响应字段：enrollment_id、registration_state、entitlement_remaining | response data dict (exactly these three keys) | flow test asserts `set(data.keys()) == {...}` |
| B12 | 活动模块先用 mock | `StubRegistrationsClient` default; `APP_REGISTRATIONS_CLIENT=http` selects `HttpRegistrationsClient` (§8 swap table) | default used by all tests/smoke |
| C1 | 交付物：接口代码 | `app/` | §4 |
| C2 | 交付物：活动模块与权益服务 mock | `app/registrations/stub.py`, `app/entitlement/stub.py` (+ eligibility stub `app/eligibility/stub.py` for step ①) | stubs record calls; tests assert them |
| C3 | 交付物：事务回滚测试 | `tests/test_acceptance.py::test_ac1_activity_failure_refunds_deduction` + `test_failed_attempt_releases_idempotency_key` | passed |
| C4 | 交付物：README 对接说明 | this README (§8 integration table) | — |
| D1 | 依赖 S3-MINI（会员小程序 v1）（可先用接口桩或 mock） | this is a server-side API; the mini program itself is not delivered — TestClient/smoke call the endpoint the way the mini program would | smoke run |

## 3. Quick start

```bash
cd 1933
python -m venv .venv && .venv/Scripts/python -m pip install -r requirements.txt   # Windows; on Linux/macOS use .venv/bin/python
cp .env.example .env      # then edit APP_DATABASE_URL if needed
set APP_DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:5432/academy_enrollments
.venv/Scripts/python -m alembic upgrade head
.venv/Scripts/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Production and full-suite verification use PostgreSQL 16. The core enrollment service also supports deterministic offline verification with SQLite: SQLite obtains `BEGIN IMMEDIATE` before checking the idempotency row and holds its database write reservation through commit/rollback. This mode runs the actual enrollment service and uses two independent sessions to verify idempotency and side-effect counts; SQLite's coarse database-wide write reservation is for local verification, while PostgreSQL advisory locks remain the production concurrency mechanism. The smoke script still needs a **fresh** PostgreSQL database because enrollments are unique per member+session.

### Offline core-flow check

SQLite ships with Python; no server or separate database setup is needed. From the repository root, install `requirements.txt` and run:

```
python -m pytest -q tests/test_offline_sqlite.py
```

The test creates a temporary SQLite database, creates the SQLAlchemy model tables, runs two concurrent service calls with the same org/key, verifies one enrollment, one idempotency row, one entitlement deduction, and one activity registration, then deletes the temporary directory with pytest's `tmp_path` fixture. The test does not connect to PostgreSQL. To run the full integration suite and PostgreSQL concurrency test, configure the PostgreSQL variables in `.env.example` and run `python -m pytest -q`.

## 4. Tests — real run output

Environment: Windows 10.0.26200 x64, PostgreSQL 16.10 for integration tests, Python 3.14.3, SQLAlchemy 2.0.44, pytest 9.2.0. The offline SQLite test requires no database service.

```
$ python -m pytest -q
......................................                                   [100%]
38 passed, 1 warning in 0.83s
```

The suite comprises 4 acceptance tests, 18 boundary tests, 15 enrollment-flow tests, and 1 offline SQLite concurrency test. The one warning in this run is Starlette's deprecation warning about using `httpx` with `starlette.testclient`. The PostgreSQL same-key test uses two independent PostgreSQL sessions; the offline test uses two independent SQLite sessions and asserts exactly one enrollment, one idempotency row, one deduction, one activity registration, and one replay response.

Model/migration parity is enforced by `alembic check` on the migrated database:

```
$ .venv/Scripts/python.exe -m alembic check
No new upgrade operations detected.
```

The verification chain also round-trips the migration (`alembic upgrade head` → `downgrade base` → `upgrade head`) and inspects the CHECK constraints with `pg_get_constraintdef`:

```
OK ck_acad_enrollments_registration_state
  got: CHECK (((registration_state)::text = ANY ((ARRAY['registered'::character varying, 'waitlisted'::character varying, 'pending_review'::character varying])::text[])))
OK ck_acad_enrollments_status
  got: CHECK (((status)::text = ANY ((ARRAY['enrolled'::character varying, 'waitlisted'::character varying, 'pending_review'::character varying])::text[])))
OK ck_acad_learning_records_status
  got: CHECK (((status)::text = 'enrolled'::text))
OK partial-unique uq_acad_enrollments_session_member present
OK partial-unique uq_acad_learning_records_enrollment present
OK partial-unique uq_acad_enrollment_idempotency_key present
```

## 5. Smoke — real run output

`scripts/smoke.py` runs 19 steps against a live uvicorn (`http://127.0.0.1:8371`) with real PostgreSQL: HTTP behavior + read-only DB checks. It ran **twice, each on a freshly created + alembic-migrated database** — both rounds `SMOKE OK: 19/19 steps passed`. Round 1 (abridged):

```
PASS  1. GET /healthz -> ok | status=200 body={'ok': True}
PASS  2. POST enroll member-east-001 (entitlement) -> 201 registered, remaining=7 | status=201
PASS  3. DB: enrollment row registered/enrolled/deducted + 1 learning record | row=[('registered', 'enrolled', True, True, 'academy')] records=1
PASS  4. POST replay same Idempotency-Key -> first result, replayed=true | status=201 replayed=True
PASS  5. DB: same key twice -> 1 enrollment + 1 idempotency row (AC2) | enrollments=1 idempotency=1
PASS  6. POST enroll non-member (authorization info) -> 201, remaining=null | status=201
PASS  7. POST closed session -> 409 signup_state=closed (AC4) | status=409 body={"code": 40900, ..., "data": {"signup_state": "closed"}}
PASS  8. POST member with 0 slots -> 409 40901 entitlement_insufficient | status=409
PASS  9. POST contact_id + non_member both -> 422 42200 | status=422 code=42200
PASS 10. POST without identity headers -> 422 42200 | status=422 code=42200
PASS 11. POST unknown session -> 404 40400 | status=404 code=40400
PASS 12. POST duplicate member (new key) -> 409 already_signed_up | status=409
PASS 13. POST waitlist session -> 201 waitlisted, remaining stays 7, DB not deducted | db_deducted=False
PASS 14. POST registration.promoted -> promoted, deduct 1 (remaining 7->6) | status=200
PASS 15. POST promoted replay -> no-op promoted=false, records still 2 | records=2
PASS 16. POST wrong event_type -> 422 42200 | status=422 code=42200
PASS 17. POST promoted unknown registration -> 404 40400 | status=404 code=40400
PASS 18. GET /api/mini/academy/enrollments/{id} -> 200 projection | status=200
PASS 19. DB census: 3 enrollments, 3 outbox academy.enrollment.created, 2 records | enrollments=3 outbox=3 records=2
SMOKE OK: 19/19 steps passed
```

## 6. API & envelope

- `POST /api/mini/academy/sessions/{sid}/enrollments` — 201 `{enrollment_id, registration_state, entitlement_remaining}`; `Idempotency-Key` replay returns the first response (`meta.replayed=true`).
- `POST /api/internal/academy/listeners/registration-promoted` — `{event_type: "registration.promoted", data: {registration_id}}`; promotion deducts 1 slot for entitlement members and writes the learning record; replay-safe. Requires the trusted identity claim `X-User-Role: integration` (otherwise 403).
- `GET /api/mini/academy/enrollments/{enrollment_id}` — read/inspection helper (not a work-order deliverable; documented here because smoke/ops use it).
- `GET /healthz`.

Identity claims (same convention as orders #1873/#1887/#1895/#1898/#1899): `X-Org-Id`, `X-Site-Id` (default `site-global`), `X-User-Id`, and `X-User-Role` (default `member`). The promotion listener requires role `integration`. These headers are trusted claims: the authentication gateway must authenticate the caller, strip any incoming copies, and inject verified values; this demo does not authenticate the headers itself. Record reads and promotion lookup filter both `org_id` and `site_id`. Envelope `{code, message, data, meta}`: business `AppError` carries its status+code; unhandled `HTTPException` → code `status*100`; request validation → `422 42200`.

Error codes: `40400` unknown session / unknown enrollment / unknown registration on the listener; `40900` not eligible (`signup_state` in `data`) / duplicate enrollment (`already_signed_up`) / Idempotency-Key reused with a different request; `40901` entitlement deduction failed (`reason=entitlement_insufficient`); `42200` validation error; `50200` activity-module call failed (deduction already refunded).

`openapi.json` is exported at the repo root (`scripts/export_openapi.py`, 9000 bytes).

## 7. Interpretations & boundary handling

The work order leaves a few points open; each interpretation is applied consistently in code and tests:

1. **Learning record timing (B6/⑤)**: 「会员报名同时写一条 status=enrolled 的学习记录」 is implemented for members whose activity-module state is `registered`. A waitlisted member is not enrolled yet — the promoted listener writes the record at promotion (B10). `pending_review` writes nothing (not confirmed). Tests: flow test asserts the record; `test_pending_review_state_no_learning_record`, `test_promotion_*`.
2. **Deduction timing vs. review (② vs ③)**: the work order numbers the steps ② deduct → ③ activity call, so a `pending_review` result (session requires review) is still deducted (it is 非候补); only step-③ failure refunds (B8). Documented; `test_pending_review_state_no_learning_record` pins the behavior.
3. **Deduction failure status**: the work order names no status for an entitlement failure → 409 `40901` (business-state conflict). `test_insufficient_entitlement_409`.
4. **Non-members and entitlement**: non-members have no entitlement account — `fee_mode=entitlement` + non-member deducts nothing and `entitlement_remaining=null`. `test_non_member_authorization_flow`.
5. **Eligibility states**: the eligibility service belongs to another work order; this order treats `{can_signup, waitlist_available}` as enrollable and everything else (closed / not_started / ended / already_signed_up / …) as 409 + `signup_state` (AC4 generalizes). Local duplicate defense: same member+session (or same non-member phone+session) → 409 `already_signed_up` backed by partial unique index `uq_acad_enrollments_session_member`; the eligibility service stays the authority. `test_duplicate_member_enrollment_conflict`, `test_duplicate_non_member_enrollment_conflict`.
6. **Empty `Idempotency-Key`**: treated as absent. `test_empty_idempotency_key_treated_as_absent`. Same key with a different request body → 409. A nonempty `(org_id, Idempotency-Key)` obtains a PostgreSQL transaction advisory lock before any external side effect; a concurrent identical request waits, then replays the committed first response. `test_concurrent_same_key_serializes_before_external_side_effects` proves it yields exactly one enrollment, idempotency row, deduction, and activity registration. The partial unique index remains the durable last line of defense.
7. **Dependency failures**: eligibility unknown session → 404; an unclassified crash of the eligibility client surfaces as HTTP 500 (not swallowed, not masked) — the real client should define a typed error; activity-module failure → 502 + refund (AC1).
8. **Tenant and caller boundaries**: queries over stored enrollments are filtered by both `org_id` and `site_id`; `test_other_site_cannot_read_or_promote_enrollment` verifies a same-org caller from another site receives 404 and cannot trigger a deduction. The promotion listener accepts only the `integration` role claim; `test_regular_member_cannot_call_promotion_listener` verifies 403 before side effects. The role/tenant headers are claims injected by the trusted authentication gateway, which must strip client-supplied copies; the service does not implement credential authentication. Audit fields on every table (`AuditMixin`), soft delete via `deleted_at` + `soft_delete_filter`, config only from env vars, no cross-border SDKs (dependencies are fastapi/uvicorn/sqlalchemy/alembic/psycopg/pydantic/pytest/httpx only), pgvector/Redis not used because this order has neither vector search nor caching needs.

## 8. Integration points (对接点)

| Stub in this repo | Real owner | Swap where | Notes |
|---|---|---|---|
| `StubSignupEligibilityClient` (`app/eligibility/stub.py`) | S3-MINI course-detail/signup-state service | `get_eligibility_client` in `app/dependencies.py` | stub ships fictional demo sessions `7f0a3d1e-2222-4c2a-9a01-0000000000a1…a5` |
| `StubEntitlementClient` (`app/entitlement/stub.py`) | entitlement (权益) service | `get_entitlement_client` | ledger (权益流水) stays inspectable for AC1-style audits |
| `StubRegistrationsClient` (`app/registrations/stub.py`) | S6-ACT activity module `POST /api/internal/events/{event_id}/registrations` | `get_registrations_client`; `APP_REGISTRATIONS_CLIENT=http` + `APP_REGISTRATIONS_BASE_URL` → `HttpRegistrationsClient` | work order: 活动模块先用 mock |
| `StubEventPublisher` (`app/publisher/stub.py`) | message bus | `get_publisher` | `academy_event_outbox` rows are the durable integration point (transactional outbox); non-member events are picked up by the lead-sync consumer (`payload.is_member=false`) |
| promotion listener route | real bus / activity-module webhook | `POST /api/internal/academy/listeners/registration-promoted` stays as the HTTP trigger, or move `handle_registration_promoted` behind the bus consumer | replay-safe by design |
| `acad_learning_records` | learning-record domain | local table here; the owning work order may absorb it | one record per enrollment (partial unique index) |
| `acad_enrollments.session_id` (no FK) | course-session table lives in order #1898's repo | cross-repo references stay plain columns | eligibility snapshot supplies `event_id` / `fee_mode` / `course_id` |

## 9. Data & confidentiality

- All names, ids, phones (e.g. `member-east-001`, `Lin Hai`, `13800001111`) and session ids are **invented for this order**; no real personal or business information; no customer names appear anywhere.
- No money fields (see header note); config/keys only via environment variables (`.env.example` contains examples only, no secrets); the repo contains no absolute machine paths.

## 10. Repository layout

```
app/
  main.py             FastAPI routes + envelope handlers
  enrollment/service.py   the work-order flow (①-⑥, idempotency, rollback, promotion)
  eligibility/        interface.py (Protocol) + stub.py + __init__.py
  entitlement/        interface.py (deduct/refund/remaining + ledger) + stub.py + __init__.py
  registrations/      interface.py + stub.py + http.py + __init__.py
  publisher/          interface.py + stub.py + __init__.py
  models/             base.py (AuditMixin/soft delete) + business.py (4 tables)
  config.py db.py errors.py identity.py schemas.py dependencies.py
alembic/              env.py + versions/0001_initial.py (CHECK/partial-unique parity with models)
tests/                PostgreSQL fixtures + 4 test files, 38 tests (including offline SQLite)
scripts/              smoke.py (19 steps) + export_openapi.py
openapi.json          exported schema (9000 bytes)
```
