"""Initial migration for order #1933 (mini-program offline-course enrollment).

Tables (all with unified base-class fields; this order has no money fields —
fee_mode=entitlement counts benefit slots, not money):
- acad_enrollments             enrollment rows; registration_state mirrors the
                               activity module (registered/waitlisted/
                               pending_review, CHECK), unique (org_id,
                               session_id, member_user_id) among non-deleted
                               member rows; session_id has NO FK (the session
                               table lives in order #1898's repo);
- acad_learning_records        member learning records (status=enrolled,
                               CHECK), one per enrollment among non-deleted;
- acad_enrollment_idempotency  Idempotency-Key storage (unique (org_id, key)
                               among non-deleted; same-transaction storage);
- academy_event_outbox         persisted academy.enrollment.created events.

Model/migration parity: the CHECK constraints and partial unique indexes here
mirror app/models/business.py exactly (lesson from order #1899 — model and
migration must not drift).

Revision ID: 0001
Revises:
Create Date: 2026-11-21
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def _audit_columns() -> list[sa.Column]:
    return [
        sa.Column("org_id", sa.String(length=64), nullable=False),
        sa.Column("site_id", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.String(length=64), nullable=True),
    ]


def upgrade() -> None:
    # --- acad_enrollments -----------------------------------------------------
    op.create_table(
        "acad_enrollments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("course_id", sa.Uuid(), nullable=True),
        sa.Column("member_user_id", sa.String(length=64), nullable=False),
        sa.Column("contact_id", sa.String(length=64), nullable=True),
        sa.Column("non_member_name", sa.String(length=120), nullable=True),
        sa.Column("non_member_phone", sa.String(length=32), nullable=True),
        sa.Column("is_member", sa.Boolean(), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False,
                  server_default=sa.text("'academy'")),
        sa.Column("event_id", sa.String(length=64), nullable=False),
        sa.Column("registration_id", sa.String(length=64), nullable=True),
        sa.Column("registration_state", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("fee_mode", sa.String(length=32), nullable=False),
        sa.Column("entitlement_deducted", sa.Boolean(), nullable=False,
                  server_default=sa.text("false")),
        sa.Column("entitlement_deduction_id", sa.String(length=64), nullable=True),
        sa.Column("idempotency_key", sa.String(length=200), nullable=True),
        sa.Column("promoted_at", sa.DateTime(timezone=True), nullable=True),
        *_audit_columns(),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "registration_state IN ('registered', 'waitlisted', 'pending_review')",
            name="ck_acad_enrollments_registration_state",
        ),
        sa.CheckConstraint(
            "status IN ('enrolled', 'waitlisted', 'pending_review')",
            name="ck_acad_enrollments_status",
        ),
    )
    op.create_index("ix_acad_enrollments_org_id", "acad_enrollments", ["org_id"])
    op.create_index("ix_acad_enrollments_site_id", "acad_enrollments", ["site_id"])
    op.create_index("ix_acad_enrollments_session_id", "acad_enrollments", ["session_id"])
    op.create_index("ix_acad_enrollments_registration_id", "acad_enrollments", ["registration_id"])
    op.create_index("ix_acad_enrollments_org_site", "acad_enrollments", ["org_id", "site_id"])
    op.create_index(
        "uq_acad_enrollments_session_member",
        "acad_enrollments",
        ["org_id", "session_id", "member_user_id"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL AND is_member"),
    )

    # --- acad_learning_records -------------------------------------------------
    op.create_table(
        "acad_learning_records",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "enrollment_id",
            sa.Uuid(),
            sa.ForeignKey("acad_enrollments.id"),
            nullable=False,
        ),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("course_id", sa.Uuid(), nullable=True),
        sa.Column("member_user_id", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False,
                  server_default=sa.text("'enrolled'")),
        *_audit_columns(),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "status IN ('enrolled')",
            name="ck_acad_learning_records_status",
        ),
    )
    op.create_index("ix_acad_learning_records_org_id", "acad_learning_records", ["org_id"])
    op.create_index("ix_acad_learning_records_site_id", "acad_learning_records", ["site_id"])
    op.create_index("ix_acad_learning_records_org_site", "acad_learning_records",
                    ["org_id", "site_id"])
    op.create_index(
        "uq_acad_learning_records_enrollment",
        "acad_learning_records",
        ["org_id", "enrollment_id"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    # --- acad_enrollment_idempotency ---------------------------------------------
    op.create_table(
        "acad_enrollment_idempotency",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=200), nullable=False),
        sa.Column("request_fingerprint", sa.String(length=64), nullable=False),
        sa.Column(
            "enrollment_id",
            sa.Uuid(),
            sa.ForeignKey("acad_enrollments.id"),
            nullable=False,
        ),
        sa.Column("status_code", sa.Integer(), nullable=False),
        sa.Column("response_body", JSONB(), nullable=False),
        *_audit_columns(),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_acad_enrollment_idempotency_org_id", "acad_enrollment_idempotency",
                    ["org_id"])
    op.create_index("ix_acad_enrollment_idempotency_site_id", "acad_enrollment_idempotency",
                    ["site_id"])
    op.create_index("ix_acad_enrollment_idempotency_org_site", "acad_enrollment_idempotency",
                    ["org_id", "site_id"])
    op.create_index(
        "uq_acad_enrollment_idempotency_key",
        "acad_enrollment_idempotency",
        ["org_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    # --- academy_event_outbox ------------------------------------------------------
    op.create_table(
        "academy_event_outbox",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "enrollment_id",
            sa.Uuid(),
            sa.ForeignKey("acad_enrollments.id"),
            nullable=False,
        ),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        *_audit_columns(),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_academy_event_outbox_org_id", "academy_event_outbox", ["org_id"])
    op.create_index("ix_academy_event_outbox_site_id", "academy_event_outbox", ["site_id"])
    op.create_index("ix_academy_event_outbox_enrollment_id", "academy_event_outbox",
                    ["enrollment_id"])


def downgrade() -> None:
    op.drop_index("ix_academy_event_outbox_enrollment_id", table_name="academy_event_outbox")
    op.drop_index("ix_academy_event_outbox_site_id", table_name="academy_event_outbox")
    op.drop_index("ix_academy_event_outbox_org_id", table_name="academy_event_outbox")
    op.drop_table("academy_event_outbox")

    op.drop_index("uq_acad_enrollment_idempotency_key", table_name="acad_enrollment_idempotency")
    op.drop_index("ix_acad_enrollment_idempotency_org_site",
                  table_name="acad_enrollment_idempotency")
    op.drop_index("ix_acad_enrollment_idempotency_site_id", table_name="acad_enrollment_idempotency")
    op.drop_index("ix_acad_enrollment_idempotency_org_id", table_name="acad_enrollment_idempotency")
    op.drop_table("acad_enrollment_idempotency")

    op.drop_index("uq_acad_learning_records_enrollment", table_name="acad_learning_records")
    op.drop_index("ix_acad_learning_records_org_site", table_name="acad_learning_records")
    op.drop_index("ix_acad_learning_records_site_id", table_name="acad_learning_records")
    op.drop_index("ix_acad_learning_records_org_id", table_name="acad_learning_records")
    op.drop_table("acad_learning_records")

    op.drop_index("uq_acad_enrollments_session_member", table_name="acad_enrollments")
    op.drop_index("ix_acad_enrollments_org_site", table_name="acad_enrollments")
    op.drop_index("ix_acad_enrollments_registration_id", table_name="acad_enrollments")
    op.drop_index("ix_acad_enrollments_session_id", table_name="acad_enrollments")
    op.drop_index("ix_acad_enrollments_site_id", table_name="acad_enrollments")
    op.drop_index("ix_acad_enrollments_org_id", table_name="acad_enrollments")
    op.drop_table("acad_enrollments")
