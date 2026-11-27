"""Mini-program caller identity passed through to downstream clients.

The identity comes from request headers (X-User-Id / X-Org-Id / X-Site-Id),
same convention as orders #1873 / #1887 / #1895 / #1898 / #1899.  The
mini-program enrollment endpoint has no admin-role requirement (a logged-in
mini-program user enrolls), so no IAM role check is involved here; the
values are forwarded to the eligibility / entitlement / activity-module
clients as-is.  All values are fictional in tests.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class UserContext:
    user_id: str
    org_id: str
    site_id: str
    role: str = "member"

    def as_dict(self) -> dict:
        return {"user_id": self.user_id, "org_id": self.org_id, "site_id": self.site_id}
