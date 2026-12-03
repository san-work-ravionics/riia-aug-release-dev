"""Workflow tier — F46 Phase 4 Experiment fetch-data endpoint.

Fetches NIFTY 50 historical day candles directly from Kite (via KiteClient) and writes
the CSV that the Experiment Backtest page reads.  Replaces the broken
``/api/experiment/fetch-data`` route that called the now-retired fno-margin-fetch middleware.

POST /api/v1/workflow/fno/experiment-fetch-data   (JWT required)
"""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Optional
import csv

import structlog
from fastapi import APIRouter, Depends, HTTPException

from rita.auth import get_current_user
from rita.config import get_settings
from rita.models.user import UserModel
from rita.schemas.fno_experiment_fetch import ExperimentFetchRequest, ExperimentFetchResponse
from rita.services.kite_gateway_client import KiteGatewayClient

log = structlog.get_logger()

router = APIRouter(prefix="/api/v1/workflow/fno", tags=["workflow:fno-experiment"])

# NIFTY 50 instrument token (Kite constant — not a lot size or trading parameter).
NIFTY50_INSTRUMENT_TOKEN = 256265

# CSV columns written by this endpoint (matches the Experiment Backtest reader).
_CANDLE_FIELDS = ["date", "open", "high", "low", "close", "volume"]


@router.post("/experiment-fetch-data", response_model=ExperimentFetchResponse)
def post_experiment_fetch_data(
    body: Optional[ExperimentFetchRequest] = None,
    current_user: UserModel = Depends(get_current_user),
) -> ExperimentFetchResponse:
    """Fetch NIFTY 50 historical day candles from Kite and write ``nifty_experiment_daily.csv``.

    ``days`` is a calendar-day budget (default 2000); a 2× buffer is used as the from-date so
    there are enough trading days even with weekends and holidays.  Raises 503 on any Kite error.
    """
    days = (body.days if body is not None else None) or 2000

    to_date = date.today()
    from_date = to_date - timedelta(days=days * 2)

    client = KiteGatewayClient.from_settings()
    result = client.historical_day_candles(NIFTY50_INSTRUMENT_TOKEN, from_date, to_date)
    if not result.ok:
        log.warning("experiment_fetch.kite_error", reason=result.reason)
        raise HTTPException(status_code=503, detail=f"kite_{result.reason}")

    candles = result.data or []

    settings = get_settings()
    out_path = Path(settings.data.input_dir) / "NIFTY" / "nifty_experiment_daily.csv"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(_CANDLE_FIELDS)
        for c in candles:
            # Kite candle format: [datetime, open, high, low, close, volume, oi]
            try:
                dt_str = str(c[0])[:10]  # keep the date part only (YYYY-MM-DD)
                writer.writerow([dt_str, c[1], c[2], c[3], c[4], c[5]])
            except (IndexError, TypeError):
                continue

    log.info("experiment_fetch.complete", rows=len(candles), file=str(out_path))
    return ExperimentFetchResponse(rows=len(candles), file="NIFTY/nifty_experiment_daily.csv")
