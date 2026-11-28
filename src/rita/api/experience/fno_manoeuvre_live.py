"""Experience Layer — F46 Phase 2 Manoeuvre live view (Refresh from Zerodha).

GET /api/v1/experience/fno/manoeuvre/live?underlying=BANKNIFTY&expiry_month=1   (JWT)

ADR-001 Tier 3, read-only: no DB session, no db.commit(), no file write of its own. Calls the
read-only Phase 1 ``KiteClient`` (positions → NFO instruments → index quote) and hands the
results to the pure builder. Only malformed/missing query params give 422; every runtime outcome
(not logged in, Kite down, unsupported underlying, no contract, builder failure) is a 200 with
``available:false`` + ``reason``. The only side effects are the Phase 1 client's in-memory ones
(expired-session flag on a 403 TokenException, the per-day NFO instruments cache).

Plain sync ``def`` on purpose: the first NFO master download of a day can block ~20 s, so
FastAPI must run this in its threadpool, never on the event loop.
"""
from __future__ import annotations

from datetime import datetime

import structlog
from fastapi import APIRouter, Depends, Query

from rita.auth import get_current_user
from rita.config import get_settings
from rita.models.user import UserModel
from rita.repositories.kite_session_file import IST
from rita.schemas.fno_manoeuvre_live import ManoeuvreLiveResponse
from rita.services.fno_manoeuvre_live_service import (
    REASON_KITE_ERROR,
    build_manoeuvre_live_payload,
)
from rita.services.kite_client import KiteClient

log = structlog.get_logger()

router = APIRouter(prefix="/api/v1/experience/fno", tags=["experience:fno-manoeuvre-live"])


def _get_client() -> KiteClient:
    return KiteClient.from_settings()


def _config_lot_size(underlying: str) -> int | None:
    """Configured lot size of ``underlying`` (``settings.instruments.<und>``), if one exists."""
    cfg = getattr(get_settings().instruments, underlying.lower(), None)
    return getattr(cfg, "lot_size", None) if cfg is not None else None


@router.get("/manoeuvre/live", response_model=ManoeuvreLiveResponse)
def get_manoeuvre_live(
    underlying: str = Query(..., pattern=r"^[A-Z]{1,20}$"),
    expiry_month: int = Query(..., ge=1, le=12),
    current_user: UserModel = Depends(get_current_user),
    client: KiteClient = Depends(_get_client),
) -> ManoeuvreLiveResponse:
    now = datetime.now(IST)
    index_symbol = get_settings().integrations.kite_index_quote_symbols.get(underlying)
    positions = instruments = quote = None
    try:  # review C5: client calls inside the try too, so "always 200" holds on its own
        if index_symbol is not None:            # A10: unsupported underlying → no Kite call at all
            positions = client.positions()
            if positions.ok:
                instruments = client.instruments_nfo()
                quote = client.quote([index_symbol])
        return build_manoeuvre_live_payload(
            underlying=underlying, expiry_month=expiry_month, today=now.date(), fetched_at=now,
            index_symbol=index_symbol, positions=positions, instruments=instruments, quote=quote,
            config_lot_size=_config_lot_size(underlying),
        )
    except Exception as exc:  # never 500 for a runtime outcome
        log.warning("manoeuvre_live.build_failed", error=type(exc).__name__)
        return ManoeuvreLiveResponse(
            available=False, reason=REASON_KITE_ERROR, message="Could not build the live view.",
            underlying=underlying, expiry_month=expiry_month, fetched_at=now.isoformat(),
        )
