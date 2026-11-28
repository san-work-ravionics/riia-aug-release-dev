"""add man_closed_legs table (Manoeuvre: exited legs kept against their group)

Revision ID: 20261128_add_man_closed_legs
Revises: 20261128_add_man_pnl_history
Create Date: 2026-11-28 18:00:00.000000

Additive only: creates man_closed_legs. No existing tables are modified.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "20261128_add_man_closed_legs"
down_revision: Union[str, Sequence[str], None] = "20261128_add_man_pnl_history"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema: create man_closed_legs table."""
    conn = op.get_bind()
    inspector = sa.inspect(conn)

    if "man_closed_legs" not in inspector.get_table_names():
        op.create_table(
            "man_closed_legs",
            sa.Column("closed_id", sa.String(), nullable=False),
            sa.Column("closed_on", sa.Date(), nullable=False),
            sa.Column("underlying", sa.String(), nullable=False),
            sa.Column("expiry_month", sa.String(), nullable=False),
            sa.Column("instrument", sa.String(), nullable=False),
            sa.Column("full", sa.String(), nullable=False),
            sa.Column("group_id", sa.String(), nullable=True),
            sa.Column("lot_count", sa.Integer(), nullable=False),
            sa.Column("realised_pnl", sa.Float(), nullable=False),
            sa.Column("source", sa.String(), nullable=False),
            sa.Column(
                "recorded_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
            ),
            sa.PrimaryKeyConstraint("closed_id"),
        )


def downgrade() -> None:
    """Downgrade schema: drop man_closed_legs table."""
    conn = op.get_bind()
    inspector = sa.inspect(conn)

    if "man_closed_legs" in inspector.get_table_names():
        op.drop_table("man_closed_legs")
