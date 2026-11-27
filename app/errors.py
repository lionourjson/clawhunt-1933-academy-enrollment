"""Business error with HTTP status + unified envelope code.

Envelope convention (same as orders #1873 / #1887 / #1895 / #1898 / #1899):

- AppError                      -> its own status_code / code (business rules)
- HTTPException(status)         -> HTTP status, code status*100 (404 -> 40400)
- RequestValidationError        -> HTTP 422, code 42200

HTTP statuses used by this order:
- 201 enrollment created
- 409 eligibility state not enrollable (AC4: signup_state=closed), duplicate
  enrollment, idempotency-key reused with a different request body,
  entitlement deduction failed (work order does not name a status for a failed
  deduction; 409 chosen as a business-state conflict — stated in README)
- 404 unknown session / unknown registration_id on the promoted-event listener
- 502 activity-module call failed (work-order step ③ failure; the deduction of
  step ② is compensated — AC1)
"""
from dataclasses import dataclass


@dataclass
class AppError(Exception):
    """NOT frozen: exception objects get __traceback__ assigned while they
    propagate, which fails on frozen dataclasses."""

    status_code: int
    code: int
    message: str
    data: dict | None = None

    def __post_init__(self) -> None:
        super().__init__(self.message)


def not_eligible(signup_state: str) -> AppError:
    """工作单步骤①：资格不是 can_signup / waitlist_available 时返回 409 与
    signup_state（AC4: closed -> 409 + signup_state=closed）。"""
    return AppError(
        status_code=409,
        code=40900,
        message=f"session is not open for enrollment (signup_state={signup_state})",
        data={"signup_state": signup_state},
    )


def conflict(message: str, data: dict | None = None) -> AppError:
    return AppError(status_code=409, code=40900, message=message, data=data)


def entitlement_failed(remaining: int | None) -> AppError:
    return AppError(
        status_code=409,
        code=40901,
        message="entitlement deduction failed",
        data={"reason": "entitlement_insufficient", "entitlement_remaining": remaining},
    )


def not_found(message: str = "resource not found") -> AppError:
    return AppError(status_code=404, code=40400, message=message)


def dependency_failed(message: str) -> AppError:
    return AppError(status_code=502, code=50200, message=message)
