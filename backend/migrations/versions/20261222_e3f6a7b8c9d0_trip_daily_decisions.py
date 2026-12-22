"""Согласование работы в день командировки."""

import sqlalchemy as sa
from alembic import op

revision = "e3f6a7b8c9d0"
down_revision = "d2e5f6a7b8c9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "trip_daily_decisions",
        sa.Column("daily_id", sa.Integer(), nullable=False),
        sa.Column("status_id", sa.Integer(), nullable=False),
        sa.Column("accepted", sa.Boolean(), nullable=False),
        sa.Column("decided_by", sa.String(100), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["daily_id"],
            ["dailies.id"],
            ondelete="CASCADE",
            name=op.f("fk_trip_daily_decisions_daily_id_dailies"),
        ),
        sa.ForeignKeyConstraint(
            ["status_id"],
            ["day_statuses.id"],
            ondelete="CASCADE",
            name=op.f("fk_trip_daily_decisions_status_id_day_statuses"),
        ),
        sa.PrimaryKeyConstraint("daily_id", "status_id", name=op.f("pk_trip_daily_decisions")),
    )


def downgrade() -> None:
    op.drop_table("trip_daily_decisions")
