"""F52 — Kite Gateway FastAPI app (port 8002).

Standalone microservice that owns all Zerodha/Kite OAuth login flow and
market-data reads. Both local and production RITA instances will connect to it
as an external provider in Phase 2.

Usage:
    KITE_GATEWAY_KEY=<secret32chars> uvicorn kite_gateway.main:app --port 8002

Environment variables:
    KITE_GATEWAY_KEY                    Required. Min 32 chars. All endpoints except
                                        GET /auth/callback require this in X-Kite-Gateway-Key.
    KITE_GATEWAY_POST_LOGIN_REDIRECT    Optional. Post-login redirect target.
                                        Default: /dashboard/fno.html?page=manoeuvre
    PYTHONPATH                          Must include riia-aug-release/src so rita.* resolves.
                                        (Or install in editable mode: pip install -e .)
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator

import structlog
from fastapi import FastAPI
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from kite_gateway.src.auth import _limiter, auth_router
from kite_gateway.src.config import get_gateway_key
from kite_gateway.src.market import market_router

log = structlog.get_logger()


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:  # noqa: ARG001
    """Validate critical configuration at startup — fail early, fail loudly."""
    get_gateway_key()   # raises RuntimeError if KITE_GATEWAY_KEY is absent or too short
    log.info("kite_gateway.started", port=8002)
    yield
    log.info("kite_gateway.stopped")


def create_app() -> FastAPI:
    app = FastAPI(
        title="Kite Gateway",
        description="Standalone Zerodha/Kite OAuth and market-data proxy for RITA.",
        version="1.0.0",
        lifespan=_lifespan,
    )

    # Rate-limiter state for slowapi (needed for @_limiter.limit decorator to work)
    app.state.limiter = _limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

    # Routers
    app.include_router(auth_router, prefix="/auth")
    app.include_router(market_router)

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("kite_gateway.main:app", host="0.0.0.0", port=8002, reload=False)
