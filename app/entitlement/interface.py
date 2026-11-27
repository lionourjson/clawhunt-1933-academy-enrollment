"""Entitlement (权益) service interface (work-order step ②).

「非候补且 fee_mode=entitlement 时调用权益服务扣减 1 门」— the entitlement
service is owned by another work order.  This order mocks it first (统一技术
约定: 接口桩先行，README 写明对接点).

The service layer only knows this Protocol:

- StubEntitlementClient (app/entitlement/stub.py) — in-process mock with
  member accounts, a deduction LEDGER (权益流水) and explicit refund
  compensation; tests inspect the ledger directly (AC1 asserts no residual
  deduction after an activity-module failure).

Compensation semantics: a deduction is an external side effect that a database
rollback cannot undo, so the enrollment flow calls ``refund`` when the
activity-module call (step ③) fails — that is the AC1 rollback.
"""
from dataclasses import dataclass
from typing import Protocol


class EntitlementError(Exception):
    """Deduction/refund refused by the entitlement service.

    Plain exception class (not a frozen dataclass): exception objects get
    __traceback__ assigned while they propagate, which fails on frozen
    dataclasses (lesson from order #1895)."""

    def __init__(self, message: str, remaining: int | None = None) -> None:
        self.remaining = remaining
        super().__init__(message)


@dataclass(frozen=True)
class Deduction:
    deduction_id: str
    member_user_id: str
    session_id: str
    quantity: int
    remaining: int


class EntitlementClient(Protocol):
    def deduct(self, member_user_id: str, session_id: str, quantity: int = 1) -> Deduction:
        """Deduct ``quantity`` benefit slots; raises EntitlementError when the
        member has not enough slots left."""
        ...

    def refund(self, deduction_id: str) -> Deduction:
        """Compensate one deduction: mark the ledger entry refunded and give
        the slots back.  AC1 calls this on activity-module failure."""
        ...

    def remaining(self, member_user_id: str) -> int:
        """Current remaining slots of one member (unknown member -> 0)."""
        ...
