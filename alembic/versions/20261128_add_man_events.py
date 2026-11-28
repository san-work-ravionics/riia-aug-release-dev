"""add man_events table + manoeuvres.und (F47 Phase 1 — Manoeuvre event history)

Revision ID: 20261128_add_man_events
Revises: 20261128_add_man_closed_legs
Create Date: 2026-11-28 21:30:00.000000

Additive only: creates man_events (+ indexes) and adds the nullable column manoeuvres.und.
Legacy manoeuvres rows keep und = NULL (no back-fill). Every step is inspector-guarded, so the
upgrade and the downgrade can run twice.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "20261128_add_man_events"
down_revision: Union[str, Sequence[str], None] = "20261128_add_man_closed_legs"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_INDEXES = (
    ("ix_man_events_und_month_ts", ["underlying", "expiry_month", "event_ts"]),
    ("ix_man_events_group", ["underlying", "expiry_month", "group_id"]),
    ("ix_man_events_instrument_ts", ["instrument", "event_ts"]),
    ("ix_man_events_trade", ["event_date", "trade_id"]),
    ("ix_man_events_roll", ["roll_id"]),
)


def upgrade() -> None:
    """Upgrade schema: create man_events and add manoeuvres.und."""
    conn = op.get_bind()
    inspector = sa.inspect(conn)

    if "man_events" not in inspector.get_table_names():
        op.create_table(
            "man_events",
            sa.Column("event_id", sa.String(), nullable=False),
            sa.Column("fill_key", sa.String(), nullable=False),
            sa.Column("source", sa.String(), nullable=False),
            sa.Column("console_confirmed", sa.Boolean(), nullable=False),
            sa.Column("user_id", sa.String(), nullable=True),
            sa.Column("event_type", sa.String(), nullable=False),
            sa.Column("event_ts", sa.DateTime(), nullable=False),
            sa.Column("event_date", sa.Date(), nullable=False),
            sa.Column("underlying", sa.String(), nullable=False),
            sa.Column("expiry_month", sa.String(), nullable=False),
            sa.Column("expiry_ym", sa.String(length=7), nullable=True),
            sa.Column("expiry_date", sa.Date(), nullable=True),
            sa.Column("instrument", sa.String(), nullable=True),
            sa.Column("full", sa.String(), nullable=False),
            sa.Column("lot_key", sa.String(), nullable=True),
            sa.Column("instrument_type", sa.String(), nullable=True),
            sa.Column("strike", sa.Float(), nullable=True),
            sa.Column("txn", sa.String(), nullable=True),
            sa.Column("qty_units", sa.Integer(), nullable=True),
            sa.Column("lot_size", sa.Integer(), nullable=True),
            sa.Column("lots", sa.Float(), nullable=True),
            sa.Column("price", sa.Float(), nullable=True),
            sa.Column("position_before", sa.Integer(), nullable=True),
            sa.Column("position_after", sa.Integer(), nullable=True),
            sa.Column("position_side", sa.String(), nullable=True),
            sa.Column("anchor", sa.Boolean(), nullable=False),
            sa.Column("realised_pnl", sa.Float(), nullable=True),
            sa.Column("spot", sa.Float(), nullable=True),
            sa.Column("spot_basis", sa.String(), nullable=True),
            sa.Column("dte", sa.Integer(), nullable=True),
            sa.Column("group_id", sa.String(), nullable=True),
            sa.Column("group_basis", sa.String(), nullable=False),
            sa.Column("group_candidates", sa.JSON(), nullable=True),
            sa.Column("from_group", sa.String(), nullable=True),
            sa.Column("to_group", sa.String(), nullable=True),
            sa.Column("group_pnl", sa.Float(), nullable=True),
            sa.Column("group_pnl_date", sa.Date(), nullable=True),
            sa.Column("trade_id", sa.String(), nullable=True),
            sa.Column("order_id", sa.String(), nullable=True),
            sa.Column("exchange_order_id", sa.String(), nullable=True),
            sa.Column("roll_id", sa.String(), nullable=True),
            sa.Column("roll_role", sa.String(), nullable=True),
            sa.Column("roll_close_event_id", sa.String(), nullable=True),
            sa.Column("roll_open_event_id", sa.String(), nullable=True),
            sa.Column("roll_trading_days", sa.Integer(), nullable=True),
            sa.Column("roll_window_basis", sa.String(), nullable=True),
            sa.Column("roll_strike_shift", sa.Float(), nullable=True),
            sa.Column("notes", sa.String(length=300), nullable=True),
            sa.Column(
                "recorded_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
            ),
            sa.Column(
                "updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
            ),
            sa.PrimaryKeyConstraint("event_id"),
            sa.UniqueConstraint("fill_key", name="uq_man_events_fill_key"),
        )
        inspector = sa.inspect(conn)

    have = {ix["name"] for ix in inspector.get_indexes("man_events")}
    for name, cols in _INDEXES:
        if name not in have:
            op.create_index(name, "man_events", cols)

    if "manoeuvres" in inspector.get_table_names():
        cols = {c["name"] for c in inspector.get_columns("manoeuvres")}
        if "und" not in cols:
            with op.batch_alter_table("manoeuvres") as batch:
                batch.add_column(sa.Column("und", sa.String(), nullable=True))


def downgrade() -> None:
    """Downgrade schema: drop manoeuvres.und and man_events, each only if present."""
    conn = op.get_bind()
    inspector = sa.inspect(conn)

    if "manoeuvres" in inspector.get_table_names():
        cols = {c["name"] for c in inspector.get_columns("manoeuvres")}
        if "und" in cols:
            with op.batch_alter_table("manoeuvres") as batch:
                batch.drop_column("und")

    if "man_events" in inspector.get_table_names():
        have = {ix["name"] for ix in inspector.get_indexes("man_events")}
        for name, _cols in _INDEXES:
            if name in have:
                op.drop_index(name, table_name="man_events")
        op.drop_table("man_events")
