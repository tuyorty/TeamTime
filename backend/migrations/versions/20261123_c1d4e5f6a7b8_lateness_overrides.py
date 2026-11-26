"""Ручные версии опоздания сотрудника за день.

Revision ID: c1d4e5f6a7b8
Revises: b0c3d4e5f6a7
"""

import sqlalchemy as sa
from alembic import op

revision = "c1d4e5f6a7b8"
down_revision = "b0c3d4e5f6a7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "day_lateness_overrides",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("employee_id", sa.Integer(), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("minutes", sa.Integer(), nullable=False),
        sa.Column("retracted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "minutes BETWEEN 0 AND 1440", name=op.f("ck_day_lateness_overrides_minutes_range")
        ),
        sa.ForeignKeyConstraint(
            ["employee_id"],
            ["employees.id"],
            name=op.f("fk_day_lateness_overrides_employee_id_employees"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_day_lateness_overrides")),
    )
    op.create_index(
        "uq_day_lateness_overrides_active",
        "day_lateness_overrides",
        ["employee_id", "date"],
        unique=True,
        postgresql_where=sa.text("retracted_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_day_lateness_overrides_active", table_name="day_lateness_overrides")
    op.drop_table("day_lateness_overrides")
