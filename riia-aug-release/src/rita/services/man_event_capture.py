"""F47 Phase 1 — background capture of Kite fills into the Manoeuvre event history.

``PUT /api/v1/portfolio/man-closed-legs`` (sent once per refreshed tile after every Refresh from
Zerodha) schedules ``run_capture_task(und, month)`` as a FastAPI BackgroundTask. The task:

* opens its OWN DB session (never the request session — project.md §8);
* is serialised by one module-level lock (review A2): the 6 tile tasks of one Refresh, and
  overlapping Refreshes, write one at a time, so SQLite never sees two capture writers and
  ``regroup`` / ``detect_rolls`` never race;
* shares one Kite read (``fetch_kite_bundle``: trades, orders, positions, NFO instruments, index
  quote) for ``manoeuvre_history.kite_fetch_ttl_seconds``, keyed by IST date, so one Refresh makes
  one set of Kite calls;
* never raises: any failure rolls back, logs ``man_events.capture_failed`` at WARNING with the
  reason (exception class, plus SQLite's own short message for an OperationalError such as
  "database is locked") — never trade content — and the refresh is unaffected.

The Kite client stays read-only (GET only, exact-path allow-list); its results never raise.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Callable, Optional

import structlog
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from rita.config import get_settings
from rita.repositories.kite_session_file import IST

log = structlog.get_logger()

_capture_lock = threading.Lock()       # A2: one capture writer per process
_bundle_lock = threading.Lock()        # single-flight Kite read
_bundle_cache: dict[str, Any] = {"day": None, "at": 0.0, "bundle": None}

_session_factory: Optional[Callable[[], Session]] = None
_client_factory: Optional[Callable[[], Any]] = None


@dataclass(frozen=True)
class KiteBundle:
    trades: Any
    orders: Any = None
    positions: Any = None
    instruments: Any = None
    quote: Any = None
    fetched_at: Optional[datetime] = None


def set_session_factory(factory: Optional[Callable[[], Session]]) -> None:
    """Tests: write captures to a throwaway DB (None = the app's SessionLocal)."""
    global _session_factory
    _session_factory = factory


def set_client_factory(factory: Optional[Callable[[], Any]]) -> None:
    """Tests: use a fake Kite client (None = ``KiteClient.from_settings``)."""
    global _client_factory
    _client_factory = factory


def reset_bundle_cache() -> None:
    with _bundle_lock:
        _bundle_cache.update({"day": None, "at": 0.0, "bundle": None})


def _new_session() -> Session:
    if _session_factory is not None:
        return _session_factory()
    from rita.database import SessionLocal
    return SessionLocal()


def _new_client() -> Any:
    if _client_factory is not None:
        return _client_factory()
    from rita.services.kite_gateway_client import KiteGatewayClient
    return KiteGatewayClient.from_settings()


def fetch_kite_bundle(client: Any, now: datetime) -> KiteBundle:
    """One Kite read shared by the tile tasks of a Refresh (TTL + single-flight lock). A failed
    ``trades`` read is cached too, so 6 tasks do not repeat a refused call; ``orders`` is
    optional (events are stored without order enrichment when it fails)."""
    ttl = get_settings().manoeuvre_history.kite_fetch_ttl_seconds
    day: date = now.astimezone(IST).date() if now.tzinfo else now.date()
    with _bundle_lock:
        cached = _bundle_cache["bundle"]
        if (cached is not None and _bundle_cache["day"] == day
                and time.monotonic() - _bundle_cache["at"] < ttl):
            return cached
        trades = client.trades()
        if not trades.ok:
            bundle = KiteBundle(trades=trades, fetched_at=now)
        else:
            orders = client.orders()
            positions = client.positions()
            instruments = client.instruments_nfo() if positions.ok else None
            symbols = list(get_settings().integrations.kite_index_quote_symbols.values())
            quote = client.quote(symbols) if positions.ok and symbols else None
            bundle = KiteBundle(trades=trades, orders=orders, positions=positions,
                                instruments=instruments, quote=quote, fetched_at=now)
        _bundle_cache.update({"day": day, "at": time.monotonic(), "bundle": bundle})
        return bundle


def _safe_reason(exc: Exception) -> str:
    """Exception class; for an OperationalError also the driver's short message (e.g. "database
    is locked"), which carries no row content."""
    if isinstance(exc, OperationalError):
        return f"{type(exc).__name__}: {str(getattr(exc, 'orig', ''))[:80]}"
    return type(exc).__name__


def run_capture_task(und: str, month: str) -> None:
    """BackgroundTask body: capture one tile's Kite fills. Never raises."""
    from rita.services.man_event_service import ManEventService

    with _capture_lock:
        db: Optional[Session] = None
        try:
            now = datetime.now(IST)
            bundle = fetch_kite_bundle(_new_client(), now)
            db = _new_session()
            res = ManEventService(db).capture_kite(und, month, bundle, now)
            if res.reason:
                log.info("man_events.capture_skipped", und=und, month=month, reason=res.reason,
                         rolls=res.rolls)
            else:
                log.info("man_events.captured", und=und, month=month, captured=res.captured,
                         updated=res.updated, rolls=res.rolls, skipped=res.skipped)
        except Exception as exc:  # never raise out of a background task
            if db is not None:
                try:
                    db.rollback()
                except Exception:  # noqa: BLE001
                    pass
            log.warning("man_events.capture_failed", und=und, month=month,
                        reason=_safe_reason(exc))
        finally:
            if db is not None:
                db.close()
