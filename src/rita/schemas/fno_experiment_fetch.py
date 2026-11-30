"""F46 Phase 4 — schema for the experiment-fetch-data workflow endpoint."""
from __future__ import annotations

from pydantic import BaseModel


class ExperimentFetchRequest(BaseModel):
    days: int = 2000


class ExperimentFetchResponse(BaseModel):
    rows: int
    file: str
