"""In-process mock of the entitlement service (work-order step ② mock).

State:
- ``accounts``: member_user_id -> remaining slots.  The constructor seeds
  FICTIONAL demo accounts (member-east-001 has 8, member-east-002 has 0,
  member-west-001 has 3) so the smoke run works out of the box; tests may
  add/override via ``add_account``;
- ``ledger``:   the 权益流水 — one entry per deduct/refund with a ``refunded``
  flag.  AC1 asserts that after an activity-module failure every deduction of
  the failed attempt is refunded (no residual deduction).

Every call is recorded in ``calls`` (op, args) so tests can assert the exact
call sequence (deduct -> refund on failure / deduct once on promotion).
"""
from app.entitlement.interface import Deduction, EntitlementError

DEMO_ACCOUNTS = (
    ("member-east-001", 8),
    ("member-east-002", 0),
    ("member-west-001", 3),
)


class StubEntitlementClient:
    def __init__(self) -> None:
        self.accounts: dict[str, int] = dict(DEMO_ACCOUNTS)
        self.ledger: list[dict] = []
        self.calls: list[dict] = []
        self._seq = 0

    # --- test controls ------------------------------------------------------
    def add_account(self, member_user_id: str, remaining: int) -> None:
        self.accounts[member_user_id] = remaining

    def reset(self) -> None:
        self.accounts.clear()
        self.ledger.clear()
        self.calls.clear()
        self._seq = 0

    # --- inspection helpers (tests) ------------------------------------------
    def active_deductions(self, member_user_id: str | None = None) -> list[dict]:
        """Ledger entries that are deducted but not (yet) refunded."""
        return [
            e
            for e in self.ledger
            if e["op"] == "deduct" and not e["refunded"]
            and (member_user_id is None or e["member_user_id"] == member_user_id)
        ]

    # --- EntitlementClient ----------------------------------------------------
    def deduct(self, member_user_id: str, session_id: str, quantity: int = 1) -> Deduction:
        remaining = self.accounts.get(member_user_id, 0)
        if remaining < quantity:
            self.calls.append(
                {"op": "deduct", "member_user_id": member_user_id, "session_id": session_id,
                 "quantity": quantity, "failed": "entitlement_insufficient"}
            )
            raise EntitlementError(
                f"member {member_user_id} has {remaining} slot(s) left, need {quantity}",
                remaining=remaining,
            )
        self._seq += 1
        deduction_id = f"ded-{self._seq:04d}"
        self.accounts[member_user_id] = remaining - quantity
        entry = {
            "deduction_id": deduction_id,
            "op": "deduct",
            "member_user_id": member_user_id,
            "session_id": session_id,
            "quantity": quantity,
            "refunded": False,
        }
        self.ledger.append(entry)
        self.calls.append({"op": "deduct", "member_user_id": member_user_id,
                           "session_id": session_id, "quantity": quantity,
                           "deduction_id": deduction_id})
        return Deduction(
            deduction_id=deduction_id,
            member_user_id=member_user_id,
            session_id=session_id,
            quantity=quantity,
            remaining=remaining - quantity,
        )

    def refund(self, deduction_id: str) -> Deduction:
        for entry in self.ledger:
            if entry["deduction_id"] == deduction_id and entry["op"] == "deduct":
                if entry["refunded"]:
                    raise EntitlementError(f"deduction {deduction_id} already refunded")
                entry["refunded"] = True
                member = entry["member_user_id"]
                self.accounts[member] = self.accounts.get(member, 0) + entry["quantity"]
                self.calls.append({"op": "refund", "deduction_id": deduction_id})
                return Deduction(
                    deduction_id=deduction_id,
                    member_user_id=member,
                    session_id=entry["session_id"],
                    quantity=entry["quantity"],
                    remaining=self.accounts[member],
                )
        raise EntitlementError(f"unknown deduction {deduction_id}")

    def remaining(self, member_user_id: str) -> int:
        return self.accounts.get(member_user_id, 0)
