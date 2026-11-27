"""Business tables for order #1933 (mini-program offline-course enrollment).

All tables inherit the unified base-class fields (AuditMixin: id UUID,
org_id, site_id, created_at, created_by, updated_at, deleted_at soft delete).
This order has NO money fields (fee_mode=entitlement counts benefit slots,
not money; the 「金额以分存整数」 rule has no carrier here — README states it).

- acad_enrollments             the enrollment row (work-order step ④); its
                               registration_state mirrors the activity
                               module's answer (registered / waitlisted /
                               pending_review). session_id has NO FK: the
                               course-session table lives in order #1898's
                               repo, cross-repo references stay plain columns
                               (README integration table);
- acad_learning_records        the member learning record (step ⑤,
                               status=enrolled; written for members whose
                               registration_state=registered, and written by
                               the promoted-listener when a waitlisted member
                               is promoted);
- acad_enrollment_idempotency  Idempotency-Key storage (B9): the first
                               response is persisted in the same transaction
                               as the enrollment, so a failed attempt rolls
                               the key away too and the client can retry with
                               the same key;
- academy_event_outbox         persisted ``academy.enrollment.created`` events
                               (transactional-outbox integration point).
"""
import uuid
from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, JSON, String, Uuid, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import AuditMixin, Base, new_uuid


class AcadEnrollment(AuditMixin, Base):
    """线下课报名（工作单步骤④）。

    registration_state 是活动模块给出的报名状态（registered / waitlisted /
    pending_review）；status 是学院侧报名状态，初始与 registration_state 一一
    对应（enrolled / waitlisted / pending_review），候补转正监听器把两者一起
    推到 registered/enrolled。
    """

    __tablename__ = "acad_enrollments"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=new_uuid)
    session_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)  # 课期表在 #1898 仓库，跨仓库不设 FK
    course_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(), nullable=True)
    member_user_id: Mapped[str] = mapped_column(String(64), nullable=False)  # X-User-Id
    contact_id: Mapped[str | None] = mapped_column(String(64), nullable=True)  # 会员路径
    non_member_name: Mapped[str | None] = mapped_column(String(120), nullable=True)  # 非会员授权信息
    non_member_phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    is_member: Mapped[bool] = mapped_column(Boolean, nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'academy'"))
    event_id: Mapped[str] = mapped_column(String(64), nullable=False)  # 活动模块的活动 id（资格快照带出）
    registration_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    registration_state: Mapped[str] = mapped_column(String(16), nullable=False)  # registered|waitlisted|pending_review
    status: Mapped[str] = mapped_column(String(16), nullable=False)  # enrolled|waitlisted|pending_review
    fee_mode: Mapped[str] = mapped_column(String(32), nullable=False)  # 资格快照带出（entitlement 才扣减）
    entitlement_deducted: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    entitlement_deduction_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    promoted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        # 活动模块只会给这三种状态（工单原文）；模型与迁移两处不漂移（#1899 教训）
        CheckConstraint(
            "registration_state IN ('registered', 'waitlisted', 'pending_review')",
            name="ck_acad_enrollments_registration_state",
        ),
        CheckConstraint(
            "status IN ('enrolled', 'waitlisted', 'pending_review')",
            name="ck_acad_enrollments_status",
        ),
        Index("ix_acad_enrollments_session_id", "session_id"),
        Index("ix_acad_enrollments_registration_id", "registration_id"),
        # 同一会员同一课期只能有一条未删除的报名（重复报名防线，H7）；
        # 软删除与候补转正（原地更新）都不受影响
        Index(
            "uq_acad_enrollments_session_member",
            "org_id",
            "session_id",
            "member_user_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL AND is_member"),
        ),
        Index("ix_acad_enrollments_org_site", "org_id", "site_id"),
    )


class AcadLearningRecord(AuditMixin, Base):
    """学习记录（工作单步骤⑤：会员报名同时写一条 status=enrolled 的学习记录）。

    候补会员在转正监听器里补写；pending_review 不写（未成行）。
    真实的学习记录域可能属于其他工单，这里本地落库并在 README 写明对接点。
    """

    __tablename__ = "acad_learning_records"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=new_uuid)
    enrollment_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("acad_enrollments.id"), nullable=False
    )
    session_id: Mapped[uuid.UUID] = mapped_column(Uuid(), nullable=False)
    course_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(), nullable=True)
    member_user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'enrolled'"))

    __table_args__ = (
        CheckConstraint(
            "status IN ('enrolled')",
            name="ck_acad_learning_records_status",
        ),
        Index(
            "uq_acad_learning_records_enrollment",
            "org_id",
            "enrollment_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index("ix_acad_learning_records_org_site", "org_id", "site_id"),
    )


class AcadEnrollmentIdempotency(AuditMixin, Base):
    """Idempotency-Key 存储（工作单：相同 key 的重复请求返回第一次的结果）。

    与报名同事务写入：报名事务回滚时 key 一并消失，客户端可以用同一个 key
    重试；成功后同 key 重放返回 response_body（第一次的响应）。
    request_fingerprint 是请求体 + 身份头的 sha256，同 key 不同请求体判 409。
    """

    __tablename__ = "acad_enrollment_idempotency"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=new_uuid)
    idempotency_key: Mapped[str] = mapped_column(String(200), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    enrollment_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("acad_enrollments.id"), nullable=False
    )
    status_code: Mapped[int] = mapped_column(Integer, nullable=False)
    response_body: Mapped[dict] = mapped_column(JSON().with_variant(JSONB, "postgresql"), nullable=False)

    __table_args__ = (
        Index(
            "uq_acad_enrollment_idempotency_key",
            "org_id",
            "idempotency_key",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index("ix_acad_enrollment_idempotency_org_site", "org_id", "site_id"),
    )


class AcademyEventOutbox(AuditMixin, Base):
    """academy.enrollment.created 事件的落库记录（同事务写入 + publisher 发出，
    真实消息总线来了以后从这里取，见 README 集成点表）。"""

    __tablename__ = "academy_event_outbox"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(), primary_key=True, default=new_uuid)
    enrollment_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(), ForeignKey("acad_enrollments.id"), nullable=False
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON().with_variant(JSONB, "postgresql"), nullable=False)

    __table_args__ = (
        Index("ix_academy_event_outbox_enrollment_id", "enrollment_id"),
    )
