"""ORM model for the man_closed_legs table.

Legs the user exited, kept against the Manoeuvre group they belonged to, so a group's P&L stays
continuous across manoeuvres (exit a call, roll down: the group shows the future + the new call +
the old call's realised P&L). Kite lists a closed leg (net quantity 0, realised pnl) only until the
next trading day, so the page records it on every Refresh from Zerodha that day.

Fields
------
closed_id      PK, uuid4 string
closed_on      Date the leg was seen closed (server date of the refresh)
underlying     "NIFTY" | "BANKNIFTY"
expiry_month   "JAN".. (the month tile)
instrument     Kite tradingsymbol
full           position label (lotKey prefix, same helper as open legs)
group_id       MAN_GROUPS id the closed lots were in; NULL = they were in the pool
lot_count      lots of this leg attributed to this group
realised_pnl   share of Kite's realised pnl for those lots
source         "kite_positions" (today's Kite net row); later "order_history" when fine-tuned
recorded_at    timestamp
A refresh replaces that day's rows for its und + month.
"""
from sqlalchemy import Column, Date, DateTime, Float, Integer, String
from sqlalchemy.sql import func

from rita.database import Base


class ManClosedLegModel(Base):
    __tablename__ = "man_closed_legs"

    closed_id = Column(String, primary_key=True)
    closed_on = Column(Date, nullable=False)
    underlying = Column(String, nullable=False)
    expiry_month = Column(String, nullable=False)
    instrument = Column(String, nullable=False)
    full = Column(String, nullable=False)
    group_id = Column(String, nullable=True)
    lot_count = Column(Integer, nullable=False, default=1)
    realised_pnl = Column(Float, nullable=False)
    source = Column(String, nullable=False, default="kite_positions")
    recorded_at = Column(DateTime, nullable=False, server_default=func.now())
