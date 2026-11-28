"""add man_pnl_history table (Manoeuvre daily P&L per group + month total)

Revision ID: 20261128_add_man_pnl_history
Revises: 20261128_add_man_group_assignments
Create Date: 2026-11-28 15:00:00.000000

Additive only: creates man_pnl_history. No existing tables are modified.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "20261128_add_man_pnl_history"
down_revision: Union[str, Sequence[str], None] = "20261128_add_man_group_assignments"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema: create man_pnl_history table."""
    conn = op.get_bind()
    inspector = sa.inspect(conn)

    if "man_pnl_history" not in inspector.get_table_names():
        op.create_table(
            "man_pnl_history",
            sa.Column("history_id", sa.String(), nullable=False),
            sa.Column("date", sa.Date(), nullable=False),
            sa.Column("underlying", sa.String(), nullable=False),
            sa.Column("expiry_month", sa.String(), nullable=False),
            sa.Column("group_id", sa.String(), nullable=False),
            sa.Column("group_name", sa.String(), nullable=True),
            sa.Column("pnl_now", sa.Float(), nullable=False),
            sa.Column("pnl_at_expiry", sa.Float(), nullable=True),
            sa.Column("sl_pnl", sa.Float(), nullable=True),
            sa.Column("target_pnl", sa.Float(), nullable=True),
            sa.Column("lot_count", sa.Integer(), nullable=False),
            sa.Column("notes", sa.String(), nullable=True),
            sa.Column(
                "recorded_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
            ),
            sa.PrimaryKeyConstraint("history_id"),
            sa.UniqueConstraint(
                "date", "underlying", "expiry_month", "group_id",
                name="uq_man_pnl_hist_day_group",
            ),
        )


def downgrade() -> None:
    """Downgrade schema: drop man_pnl_history table."""
    conn = op.get_bind()
    inspector = sa.inspect(conn)

    if "man_pnl_history" in inspector.get_table_names():
        op.drop_table("man_pnl_history")
