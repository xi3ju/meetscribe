"""TRACEN resilience: idempotency_keys table + job retry/DLQ columns.

Revision ID: 0002_resilience
Revises: 0001_initial
Create Date: 2026-12-03
"""
from alembic import op
import sqlalchemy as sa

revision = "0002_resilience"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "idempotency_keys",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("owner_user_id", sa.String(36), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("scope", sa.String(100), nullable=False),
        sa.Column("key", sa.String(255), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("response_status", sa.Integer, nullable=False),
        sa.Column("response_body_json", sa.Text, nullable=False),
        sa.Column("created_at", sa.DateTime),
        sa.Column("expires_at", sa.DateTime),
    )
    op.create_index("ix_idempotency_keys_owner", "idempotency_keys", ["owner_user_id"])
    # Batch mode: SQLite cannot ALTER a table to add a constraint (it needs
    # the copy-and-move strategy). Batch mode renders as plain ALTER on
    # Postgres, so this migration works on both databases.
    with op.batch_alter_table("idempotency_keys") as batch_op:
        batch_op.create_unique_constraint("uq_idempotency_owner_scope_key",
                                          ["owner_user_id", "scope", "key"])
    # Job retries + dead-letter queue (Topic 15).
    op.add_column("jobs", sa.Column("attempts", sa.Integer, nullable=False, server_default="0"))
    op.add_column("jobs", sa.Column("max_attempts", sa.Integer, nullable=False, server_default="3"))
    op.add_column("jobs", sa.Column("next_retry_at", sa.DateTime, nullable=True))


def downgrade() -> None:
    op.drop_column("jobs", "next_retry_at")
    op.drop_column("jobs", "max_attempts")
    op.drop_column("jobs", "attempts")
    op.drop_constraint("uq_idempotency_owner_scope_key", "idempotency_keys", type_="unique")
    op.drop_index("ix_idempotency_keys_owner", table_name="idempotency_keys")
    op.drop_table("idempotency_keys")
