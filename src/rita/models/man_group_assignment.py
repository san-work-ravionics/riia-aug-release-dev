"""ORM model for the man_group_assignments table.

One row per underlying + expiry month on the FnO Manoeuvre page. Stores the
user's group setup so it survives reloads and other browsers.

Fields
------
assignment_id  PK, uuid4 string
underlying     "NIFTY" | "BANKNIFTY"
expiry_month   Three-letter month, e.g. "JAN" (same key the page uses)
group_state    JSON {group_id: {"name": str, "view": str}}: group name/view overrides
assign         JSON {lot_key: group_id}: which group each lot sits in
updated_at     Auto-updated timestamp
"""
from sqlalchemy import JSON, Column, DateTime, String, UniqueConstraint
from sqlalchemy.sql import func

from rita.database import Base


class ManGroupAssignmentModel(Base):
    __tablename__ = "man_group_assignments"
    __table_args__ = (
        UniqueConstraint("underlying", "expiry_month", name="uq_man_group_und_month"),
    )

    assignment_id = Column(String, primary_key=True)
    underlying = Column(String, nullable=False)
    expiry_month = Column(String, nullable=False)
    group_state = Column(JSON, nullable=False, default=dict)
    assign = Column(JSON, nullable=False, default=dict)
    updated_at = Column(DateTime, nullable=False, server_default=func.now(), onupdate=func.now())
