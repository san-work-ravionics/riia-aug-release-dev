"""F52 — Gateway market data router: positions, quote, orders, trades, instruments/nfo.

All endpoints require the X-Kite-Gateway-Key header (via _require_gateway_key from auth.py).
KiteClient is created per request via KiteClient.from_settings() — no state held here.

Responses follow the two-field pattern: {"<data_key>": [...], "error": str|null}
"""
from __future__ import annotations

import structlog
from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse

from kite_gateway.src.auth import _require_gateway_key
from kite_gateway.src.session import KiteClient

log = structlog.get_logger()

market_router = APIRouter(tags=["gateway:market"])

_NO_STORE = {"Cache-Control": "no-store"}


def _client() -> KiteClient:
    return KiteClient.from_settings()


@market_router.get("/positions")
def gateway_positions(
    _key: None = Depends(_require_gateway_key),
    client: KiteClient = Depends(_client),
) -> JSONResponse:
    """GET /positions — Kite portfolio positions."""
    result = client.positions()
    return JSONResponse(
        content={"positions": result.data, "error": result.message if not result.ok else None},
        headers=_NO_STORE,
    )


@market_router.get("/quote")
def gateway_quote(
    instruments: str = Query(description="Comma-separated EXCHANGE:SYMBOL list, e.g. NSE:NIFTY 50"),
    _key: None = Depends(_require_gateway_key),
    client: KiteClient = Depends(_client),
) -> JSONResponse:
    """GET /quote?instruments=... — Kite quotes for the given instruments."""
    if not instruments or not instruments.strip():
        return JSONResponse(status_code=400, content={"quotes": None, "error": "instruments param is required"},
                            headers=_NO_STORE)
    symbols = [s.strip() for s in instruments.split(",") if s.strip()]
    if not symbols:
        return JSONResponse(status_code=400, content={"quotes": None, "error": "instruments list is empty"},
                            headers=_NO_STORE)
    result = client.quote(symbols)
    return JSONResponse(
        content={"quotes": result.data, "error": result.message if not result.ok else None},
        headers=_NO_STORE,
    )


@market_router.get("/orders")
def gateway_orders(
    _key: None = Depends(_require_gateway_key),
    client: KiteClient = Depends(_client),
) -> JSONResponse:
    """GET /orders — today's Kite order book."""
    result = client.orders()
    return JSONResponse(
        content={"orders": result.data, "error": result.message if not result.ok else None},
        headers=_NO_STORE,
    )


@market_router.get("/trades")
def gateway_trades(
    _key: None = Depends(_require_gateway_key),
    client: KiteClient = Depends(_client),
) -> JSONResponse:
    """GET /trades — today's Kite fills."""
    result = client.trades()
    return JSONResponse(
        content={"trades": result.data, "error": result.message if not result.ok else None},
        headers=_NO_STORE,
    )


@market_router.get("/instruments/nfo")
def gateway_instruments_nfo(
    _key: None = Depends(_require_gateway_key),
    client: KiteClient = Depends(_client),
) -> JSONResponse:
    """GET /instruments/nfo — NFO instruments master (cached per IST date)."""
    result = client.instruments_nfo()
    return JSONResponse(
        content={"instruments": result.data, "error": result.message if not result.ok else None},
        headers=_NO_STORE,
    )
