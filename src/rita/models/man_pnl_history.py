"""ORM model for the man_pnl_history table.

Daily P&L points for the Manoeuvre page: one row per date + underlying + expiry
month + group, plus one row with group_id "total" for the whole month tile.
Recorded on every Refresh from Zerodha (and on Save Snapshot); the last write of
a day replaces that day's rows.

Separate from the `portfolio` table on purpose: GET /portfolio/summary sums every
`portfolio` row into the Overview KPIs, so history rows there would distort them.
"""
from sqlalchemy import Column, Date, DateTime, Float, Integer, String, UniqueConstraint
from sqlalchemy.sql import func

from rita.database import Base


class ManPnlHistoryModel(Base):
    __tablename__ = "man_pnl_history"
    __table_args__ = (
        UniqueConstraint(
            "date", "underlying", "expiry_month", "group_id", name="uq_man_pnl_hist_day_group"
        ),
    )

    history_id = Column(String, primary_key=True)
    date = Column(Date, nullable=False)
    underlying = Column(String, nullable=False)
    expiry_month = Column(String, nullable=False)
    group_id = Column(String, nullable=False)          # MAN_GROUPS id, or "total"
    group_name = Column(String, nullable=True)
    pnl_now = Column(Float, nullable=False)
    pnl_at_expiry = Column(Float, nullable=True)       # null when any lot has no expiry value
    sl_pnl = Column(Float, nullable=True)
    target_pnl = Column(Float, nullable=True)
    lot_count = Column(Integer, nullable=False, default=0)
    notes = Column(String, nullable=True)
    recorded_at = Column(DateTime, nullable=False, server_default=func.now())
