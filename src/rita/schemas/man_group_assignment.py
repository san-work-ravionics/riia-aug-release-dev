"""Pydantic schemas for Manoeuvre group assignments (man_group_assignments table)."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ManGroupAssignmentSchema(BaseModel):
    """One stored row: the group setup of one underlying + expiry month."""

    assignment_id: str
    underlying: str
    expiry_month: str
    group_state: dict[str, Any] = Field(default_factory=dict)
    assign: dict[str, Any] = Field(default_factory=dict)
    updated_at: datetime | None = None

    model_config = {"from_attributes": True}


class ManGroupsSaveRequest(BaseModel):
    """PUT /api/v1/portfolio/man-groups body, as sent by manoeuvre.js manSave()."""

    model_config = ConfigDict(populate_by_name=True)

    month: str = Field(min_length=1, max_length=8)
    und: str = Field(min_length=1, max_length=32)
    group_state: dict[str, Any] = Field(default_factory=dict, alias="groupState")
    assign: dict[str, Any] = Field(default_factory=dict)


class ManGroupsResponse(BaseModel):
    """GET (with month + und) and PUT response, as read by manoeuvre.js manLoad()."""

    model_config = ConfigDict(populate_by_name=True)

    group_state: dict[str, Any] = Field(default_factory=dict, serialization_alias="groupState")
    assign: dict[str, Any] = Field(default_factory=dict)
