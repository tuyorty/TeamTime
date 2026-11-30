"""Независимый оклад в рублях и его история.

Revision ID: d2e5f6a7b8c9
Revises: c1d4e5f6a7b8
"""

import sqlalchemy as sa
from alembic import op

revision = "d2e5f6a7b8c9"
down_revision = "c1d4e5f6a7b8"
branch_labels = None
depends_on = None

TABLES = ("employees", "employee_terms")


def upgrade() -> None:
    for table in TABLES:
        op.add_column(table, sa.Column("fixed_salary", sa.Numeric(12, 2), nullable=True))
        op.create_check_constraint(
            op.f(f"ck_{table}_salary_non_negative"), table, "fixed_salary >= 0"
        )
        op.execute(
            f"UPDATE {table} SET fixed_salary = ROUND(monthly_norm_minutes * hourly_rate / 60, 2)"
        )


def downgrade() -> None:
    for table in reversed(TABLES):
        op.drop_constraint(op.f(f"ck_{table}_salary_non_negative"), table, type_="check")
        op.drop_column(table, "fixed_salary")
