"""add man_group_assignments table (Manoeuvre group setup per underlying + month)

Revision ID: 20261128_add_man_group_assignments
Revises: 20261115_add_algo_registry
Create Date: 2026-11-28 12:00:00.000000

Additive only: creates man_group_assignments. No existing tables are modified.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "20261128_add_man_group_assignments"
down_revision: Union[str, Sequence[str], None] = "20261115_add_algo_registry"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema: create man_group_assignments table."""
    conn = op.get_bind()
    inspector = sa.inspect(conn)

    if "man_group_assignments" not in inspector.get_table_names():
        op.create_table(
            "man_group_assignments",
            sa.Column("assignment_id", sa.String(), nullable=False),
            sa.Column("underlying", sa.String(), nullable=False),
            sa.Column("expiry_month", sa.String(), nullable=False),
            sa.Column("group_state", sa.JSON(), nullable=False),
            sa.Column("assign", sa.JSON(), nullable=False),
            sa.Column(
                "updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
            ),
            sa.PrimaryKeyConstraint("assignment_id"),
            sa.UniqueConstraint("underlying", "expiry_month", name="uq_man_group_und_month"),
        )


def downgrade() -> None:
    """Downgrade schema: drop man_group_assignments table."""
    conn = op.get_bind()
    inspector = sa.inspect(conn)

    if "man_group_assignments" in inspector.get_table_names():
        op.drop_table("man_group_assignments")
