"""ORM model for the man_events table (F47 Phase 1 — Manoeuvre event history).

One row per fill (Kite ``/trades`` today, F42 Console tradebook for past days), per derived roll,
or per Manoeuvre page action (assign / unassign / remove). Naive datetimes are IST, the same as
F42 ``order_execution_time``.

source
------
``kite_trades``     a Kite fill captured on Refresh from Zerodha
``console_import``  a Console tradebook fill (F42 import back-fill)
``page``            a Manoeuvre page action (mirrors the ``manoeuvres`` action log)
``derived``         a roll row, derived from a close + the replacing open (never a fill)

Idempotency: ``fill_key`` is UNIQUE — ``YYYY-MM-DD|TRADINGSYMBOL|trade_id`` for fills (``#flip``
suffix for the open half of a sign flip), ``page|<manoeuvre_id>`` for page rows and
``roll|<close fill_key>|<open fill_key>`` for roll rows.

Realised P&L basis (review A1): ``realised_pnl`` is FIFO over the stored fills of the instrument at
their ACTUAL fill prices, GROSS of charges (brokerage, STT, exchange fees, GST, stamp duty are not
deducted). It is NULL when any matched opening unit has no stored fill (never estimated). Kite's
``kite_positions`` closed legs keep Kite's own basis (Kite's position pnl), so the two can differ.
"""
from sqlalchemy import (
    JSON, Boolean, Column, Date, DateTime, Float, Index, Integer, String, UniqueConstraint,
)
from sqlalchemy.sql import func

from rita.database import Base


class ManEventModel(Base):
    __tablename__ = "man_events"
    __table_args__ = (
        UniqueConstraint("fill_key", name="uq_man_events_fill_key"),
        Index("ix_man_events_und_month_ts", "underlying", "expiry_month", "event_ts"),
        Index("ix_man_events_group", "underlying", "expiry_month", "group_id"),
        Index("ix_man_events_instrument_ts", "instrument", "event_ts"),
        Index("ix_man_events_trade", "event_date", "trade_id"),
        Index("ix_man_events_roll", "roll_id"),
    )

    event_id = Column(String, primary_key=True)
    fill_key = Column(String, nullable=False)
    source = Column(String, nullable=False)
    console_confirmed = Column(Boolean, nullable=False, default=False)
    user_id = Column(String, nullable=True)
    event_type = Column(String, nullable=False)
    event_ts = Column(DateTime, nullable=False)
    event_date = Column(Date, nullable=False)
    underlying = Column(String, nullable=False)
    expiry_month = Column(String, nullable=False)
    expiry_ym = Column(String(7), nullable=True)
    expiry_date = Column(Date, nullable=True)
    instrument = Column(String, nullable=True)
    full = Column(String, nullable=False)
    lot_key = Column(String, nullable=True)
    instrument_type = Column(String, nullable=True)
    strike = Column(Float, nullable=True)
    txn = Column(String, nullable=True)
    qty_units = Column(Integer, nullable=True)
    lot_size = Column(Integer, nullable=True)
    lots = Column(Float, nullable=True)
    price = Column(Float, nullable=True)
    position_before = Column(Integer, nullable=True)
    position_after = Column(Integer, nullable=True)
    position_side = Column(String, nullable=True)
    anchor = Column(Boolean, nullable=False, default=False)
    realised_pnl = Column(Float, nullable=True)
    spot = Column(Float, nullable=True)
    spot_basis = Column(String, nullable=True)
    dte = Column(Integer, nullable=True)
    group_id = Column(String, nullable=True)
    group_basis = Column(String, nullable=False, default="pool")
    group_candidates = Column(JSON, nullable=True)
    from_group = Column(String, nullable=True)
    to_group = Column(String, nullable=True)
    group_pnl = Column(Float, nullable=True)
    group_pnl_date = Column(Date, nullable=True)
    trade_id = Column(String, nullable=True)
    order_id = Column(String, nullable=True)
    exchange_order_id = Column(String, nullable=True)
    roll_id = Column(String, nullable=True)
    roll_role = Column(String, nullable=True)
    roll_close_event_id = Column(String, nullable=True)
    roll_open_event_id = Column(String, nullable=True)
    roll_trading_days = Column(Integer, nullable=True)
    roll_window_basis = Column(String, nullable=True)
    roll_strike_shift = Column(Float, nullable=True)
    notes = Column(String(300), nullable=True)
    recorded_at = Column(DateTime, nullable=False, server_default=func.now())
    updated_at = Column(DateTime, nullable=False, server_default=func.now(), onupdate=func.now())
