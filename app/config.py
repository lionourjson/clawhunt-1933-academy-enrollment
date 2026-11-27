"""Configuration is read from environment variables only (see .env.example).

Work-order contract constants (the eligibility states this order accepts, the
``source=academy`` tag, the idempotency-key header name, the promoted-event
name) are work-order semantics, so they live in the code
(app/enrollment/service.py), not in the environment.
Deployment settings that operators need to tune (database URL, activity-module
base URL) are environment variables below.
"""
import os


def _get(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


APP_ENV = _get("APP_ENV", "dev")

# Business database, e.g.:
# postgresql+psycopg://app_user:app_pass@127.0.0.1:5432/academy_enrollments
DATABASE_URL = _get(
    "APP_DATABASE_URL",
    "postgresql+psycopg://postgres@127.0.0.1:5432/academy_enrollments",
)

# Admin connection used by pytest's conftest to create the test database
DATABASE_ADMIN_URL = _get(
    "APP_DATABASE_ADMIN_URL",
    "postgresql+psycopg://postgres@127.0.0.1:5432/postgres",
)

# Signup-eligibility service (work-order step ①). "stub" = in-process mock
# (default); another work order owns the real service — swap get_eligibility_client
# in app/dependencies.py (README §8 integration table).
ELIGIBILITY_CLIENT = _get("APP_ELIGIBILITY_CLIENT", "stub")

# Entitlement (权益) service (work-order step ②). "stub" = in-process mock.
ENTITLEMENT_CLIENT = _get("APP_ENTITLEMENT_CLIENT", "stub")

# Activity-module registrations client (work-order step ③). Work order:
# 活动模块先用 mock. APP_REGISTRATIONS_CLIENT=http selects HttpRegistrationsClient
# against APP_REGISTRATIONS_BASE_URL for the real S6-ACT service.
REGISTRATIONS_CLIENT = _get("APP_REGISTRATIONS_CLIENT", "stub")
REGISTRATIONS_BASE_URL = _get("APP_REGISTRATIONS_BASE_URL", "http://127.0.0.1:9000")

# HTTP request timeout (seconds) for the http activity-module client.
REGISTRATIONS_TIMEOUT_SECONDS = float(_get("APP_REGISTRATIONS_TIMEOUT_SECONDS", "5"))

HOST = _get("APP_HOST", "127.0.0.1")
PORT = int(_get("APP_PORT", "8000"))
