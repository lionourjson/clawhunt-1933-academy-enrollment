"""Request schemas for the mini-program enrollment endpoint and the
promotion listener.

- EnrollmentCreate: 「传 contact_id 或非会员授权信息」 — exactly one of the
  two must be present (model_validator, both/neither -> 422 42200);
- NonMemberAuthorization: name + phone + consent=true (a non-member must
  explicitly consent; consent=false -> 422);
- RegistrationPromotedEvent: the activity module's promoted event; the
  listener only accepts event_type="registration.promoted" (a misrouted
  event -> 422).
"""
from typing import Literal

from pydantic import BaseModel, Field, model_validator


class NonMemberAuthorization(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    phone: str = Field(min_length=5, max_length=32)
    consent: Literal[True]


class EnrollmentCreate(BaseModel):
    contact_id: str | None = Field(default=None, min_length=1, max_length=64)
    non_member: NonMemberAuthorization | None = None

    @model_validator(mode="after")
    def exactly_one_identity(self) -> "EnrollmentCreate":
        has_member = self.contact_id is not None
        has_non_member = self.non_member is not None
        if has_member == has_non_member:
            raise ValueError(
                "provide exactly one of contact_id (member) or non_member authorization info"
            )
        return self


class RegistrationPromotedData(BaseModel):
    registration_id: str = Field(min_length=1, max_length=64)


class RegistrationPromotedEvent(BaseModel):
    event_type: str = Field(min_length=1, max_length=64)
    data: RegistrationPromotedData

    @model_validator(mode="after")
    def must_be_promoted_event(self) -> "RegistrationPromotedEvent":
        if self.event_type != "registration.promoted":
            raise ValueError("listener only accepts event_type=registration.promoted")
        return self
