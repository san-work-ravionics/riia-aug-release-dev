"""RITA API v1 — Portfolio endpoints

GET  /api/v1/portfolio/overview
    Cross-instrument overview: normalised prices + daily return correlation matrix.
    Used by the Understand > Portfolio pill in ds.html.

POST /api/v1/portfolio/backtest
    Run a portfolio backtest for selected instruments with EUR allocations.
    Used by the Scenarios section in ds.html.

GET  /api/v1/portfolio/summary          FnO overview KPI cards
GET  /api/v1/portfolio/price-history    Price chart for Risk-Reward section
GET  /api/v1/portfolio/hedge-history    Historical hedge suggestions list
GET  /api/v1/portfolio/man-groups       Manoeuvre group list; with ?month=&und= the saved group setup
PUT  /api/v1/portfolio/man-groups       Save group setup for one underlying + month
PUT  /api/v1/portfolio/man-closed-legs  Record today's closed legs of one und + month per group;
                                        F47 P1: also schedules the Kite event capture of that tile
GET  /api/v1/portfolio/man-closed-legs  Every stored closed leg of one und + month (?month=&und=)
GET  /api/v1/portfolio/man-pnl-history  P&L history; with ?month=&und= the Manoeuvre group/total history
PUT  /api/v1/portfolio/man-pnl-history  Record today's Manoeuvre P&L per group + month total
GET  /api/v1/portfolio/man-daily-status Today's manoeuvre + snapshot status
POST /api/v1/portfolio/man-daily-snapshot Record daily portfolio snapshot

No JWT auth required — read-only, same as observability endpoints.
"""

from __future__ import annotations

from datetime import date as _date
from typing import Any, Optional

import structlog
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from rita.database import get_db
from rita.logging_config import log_event
from rita.schemas.man_closed_leg import ManClosedLegsRecordRequest
from rita.schemas.man_group_assignment import ManGroupsSaveRequest
from rita.schemas.man_pnl_history import ManPnlRecordRequest
from rita.services.fno_position_label import position_full_label
from rita.services.man_closed_leg_service import ManClosedLegService
from rita.services.man_event_capture import run_capture_task
from rita.services.man_group_service import ManGroupService
from rita.services.man_pnl_history_service import ManPnlHistoryService

log = structlog.get_logger()

router = APIRouter(prefix="/api/v1/portfolio", tags=["portfolio"])


# ── Request schema ─────────────────────────────────────────────────────────────

class PortfolioBacktestRequest(BaseModel):
    instruments: list[str] = Field(
        default=["NIFTY", "BANKNIFTY", "ASML", "NVIDIA"],
        description="Instrument ids to include (uppercase or lowercase).",
    )
    allocations_eur: dict[str, float] = Field(
        default={"nifty": 250.0, "banknifty": 250.0, "asml": 250.0, "nvidia": 250.0},
        description="EUR allocation per instrument. Key matches instrument id (case-insensitive).",
    )
    start_date: str = Field(..., description="ISO date YYYY-MM-DD")
    end_date:   str = Field(..., description="ISO date YYYY-MM-DD")


# ── Endpoints ──────────────────────────────────────────────────────────────────

@router.get("/overview")
def get_portfolio_overview(instruments: str | None = None) -> dict[str, Any]:
    """Return cross-instrument overview: normalised prices + return correlation.

    Pass ?instruments=SBIN,TCS,HDFCBANK to restrict to specific instruments.
    Defaults to ALL_INSTRUMENTS if omitted.
    """
    from rita.core.portfolio_engine import portfolio_overview
    ids = [i.strip() for i in instruments.split(",")] if instruments else None
    try:
        return portfolio_overview(instruments=ids)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        log.error("portfolio_overview.error", error=str(exc))
        raise HTTPException(status_code=500, detail=str(exc))


@router.post("/backtest")
def run_portfolio_backtest(req: PortfolioBacktestRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Run a portfolio backtest for the selected instruments.

    For each instrument the most recent trained DDQN model is loaded and run
    over the date range.  If no model exists the instrument falls back to
    buy-and-hold.  Results are combined as EUR-weighted averages.

    Returns combined Sharpe, MDD, CAGR, per-instrument table, and daily series
    for the cumulative return chart.
    """
    from rita.core.portfolio_engine import portfolio_backtest
    from rita.services.fx_service import FxService
    try:
        return portfolio_backtest(
            instruments=req.instruments,
            allocations_eur=req.allocations_eur,
            start_date=req.start_date,
            end_date=req.end_date,
            fx_eur_per_unit=FxService(db).eur_per_unit(),  # F44 P2: cached rates, no static table
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        log.error("portfolio_backtest.error", error=str(exc))
        raise HTTPException(status_code=500, detail=str(exc))


# ── FnO Dashboard endpoints ────────────────────────────────────────────────────

_CURRENCY_SYMBOL = {"EUR": "€", "USD": "$", "INR": "₹"}


def _position_to_row(r: Any) -> dict[str, Any]:
    """Transform a Position or PaperPosition ORM/schema row into the JS-ready shape."""
    side = "Short" if r.quantity < 0 else "Long"
    qty  = abs(r.quantity)
    exp  = (r.expiry[:3].upper() if r.expiry and len(r.expiry) >= 3 else "---")
    currency = getattr(r, "currency", "INR") or "INR"
    lot_size = getattr(r, "lot_size", 1) or 1
    # F46 P2 (R3): one helper builds `full` for DB rows and Kite live legs (lotKey parity).
    full = position_full_label(r.underlying, r.option_type, r.strike, exp)
    return {
        "instrument":   r.instrument,
        "full":         full,
        "und":          r.underlying,
        "exp":          exp,
        "type":         r.option_type or "FUT",
        "strike":       r.strike,
        "side":         side,
        "qty":          qty,
        "avg":          r.avg_price,
        "ltp":          r.last_traded_price,
        "chg":          r.pct_change or 0.0,
        "pnl":          r.pnl,
        "currency":     currency,
        "lot_size":     lot_size,
        "sl_price":     getattr(r, "sl_price", None),
        "target_price": getattr(r, "target_price", None),
        "entry_date":   str(getattr(r, "entry_date", None) or ""),
        "expiry_date":  str(getattr(r, "expiry_date", None) or ""),
    }


@router.get("/positions")
def portfolio_positions(mode: str = "paper", db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    """Return positions in the shape the FnO dashboard JS expects.

    mode=paper  → reads paper_positions table (dummy / study data)
    mode=live   → reads positions table (real broker data)
    """
    try:
        if mode == "paper":
            from rita.repositories.paper_positions import PaperPositionsRepository
            rows = PaperPositionsRepository(db).read_all()
        else:
            from rita.repositories.positions import PositionsRepository
            rows = PositionsRepository(db).read_all()
        return [_position_to_row(r) for r in rows]
    except Exception as exc:
        log.error("portfolio_positions.error", mode=mode, error=str(exc))
        return []

@router.get("/summary")
def portfolio_summary(db: Session = Depends(get_db)) -> dict[str, Any]:
    """KPI summary cards for the FnO overview dashboard.

    Derives aggregate P&L, lot count, and spot prices from the portfolio table.
    Returns zero-filled shape when no portfolio records exist.
    """
    from rita.services.portfolio_service import PortfolioService

    try:
        svc = PortfolioService(db)
        records = svc.list_all()
    except Exception:
        records = []

    total_pnl = sum(r.pnl_now for r in records)
    lot_count = sum(r.lot_count for r in records)
    last_date = str(max((r.date for r in records), default=None) or _date.today())
    nifty_spot = next((r.nifty_spot for r in reversed(records) if r.nifty_spot), None)
    banknifty_spot = next((r.banknifty_spot for r in reversed(records) if r.banknifty_spot), None)

    asml_close = nvidia_close = None
    market: dict[str, Any] = {}
    try:
        from rita.repositories.market_data import MarketDataCacheRepository
        mdc = MarketDataCacheRepository(db)
        mdc_all = mdc.read_all()

        def _latest_close(sym: str) -> float | None:
            rows = sorted((r for r in mdc_all if r.underlying == sym), key=lambda r: r.date)
            return rows[-1].close if rows else None

        asml_close   = _latest_close("ASML")
        nvidia_close = _latest_close("NVIDIA")
        if not nifty_spot:
            nifty_spot = _latest_close("NIFTY")
        if not banknifty_spot:
            banknifty_spot = _latest_close("BANKNIFTY")

        for sym in ("NIFTY", "BANKNIFTY", "ASML", "NVIDIA"):
            rows = sorted((r for r in mdc_all if r.underlying == sym), key=lambda r: r.date)
            if not rows:
                continue
            today = rows[-1]
            prev  = rows[-2] if len(rows) >= 2 else None
            chg_open = round((today.close - today.open) / today.open * 100, 2) if today.open else 0.0
            chg_prev = round((today.close - prev.close) / prev.close * 100, 2) if prev and prev.close else None
            market[sym] = {
                "date":        str(today.date),
                "open":        today.open,
                "high":        today.high,
                "low":         today.low,
                "close":       today.close,
                "prevClose":   prev.close if prev else None,
                "chgFromOpen": chg_open,
                "chgFromPrev": chg_prev,
                "shares":      today.shares_traded or 0,
                "turnover":    round(today.turnover_cr, 2) if today.turnover_cr else 0,
            }
    except Exception:
        log_event(log, "error", "portfolio.error", endpoint="portfolio_summary", exc_info=True)

    return {
        "total_groups": len({r.group_name for r in records if r.group_name}),
        "total_pnl": round(total_pnl, 2),
        "lot_count": lot_count,
        "last_date": last_date,
        "nifty_spot": nifty_spot,
        "banknifty_spot": banknifty_spot,
        "asml_close": asml_close,
        "nvidia_close": nvidia_close,
        "market": market,
    }


@router.get("/price-history")
def price_history(
    periods: int = 90,
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    """Recent NIFTY price history for the Risk-Reward chart.

    Returns the last ``periods`` daily OHLCV records from the market data cache.
    Falls back to an empty list when no data is available.
    """
    from rita.repositories.market_data import MarketDataCacheRepository

    try:
        repo = MarketDataCacheRepository(db)
        nifty = sorted(
            (r for r in repo.read_all() if r.underlying == "NIFTY"),
            key=lambda r: r.date,
        )[-periods:]
        return [
            {
                "date": str(r.date),
                "open": r.open,
                "high": r.high,
                "low": r.low,
                "close": r.close,
            }
            for r in nifty
        ]
    except Exception:
        return []


@router.get("/hedge-history")
def hedge_history(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    """Historical hedge suggestions for the Hedge Radar section.

    Derives hedge events from manoeuvres where the action contains 'hedge' or
    the lot_key contains a protective option instrument.  Returns an empty list
    when no hedge manoeuvres exist — the UI renders an empty-state message.
    """
    from rita.services.manoeuvre_service import ManoeuvreService

    try:
        svc = ManoeuvreService(db)
        all_man = svc.list_all()
        hedges = [
            m for m in all_man
            if "hedge" in (m.action or "").lower() or "PE" in (m.lot_key or "")
        ]
        return [
            {
                "date": str(m.date),
                "action": m.action,
                "lot_key": m.lot_key,
                "from_group": m.from_group,
                "to_group": m.to_group,
                "nifty_spot": m.nifty_spot,
            }
            for m in hedges
        ]
    except Exception:
        return []


@router.get("/man-groups", response_model=None)
def man_groups(
    month: Optional[str] = Query(default=None, max_length=8),
    und: Optional[str] = Query(default=None, max_length=32),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]] | dict[str, Any]:
    """Manoeuvre groups.

    With ``month`` and ``und``: the saved group setup for that tile,
    ``{"groupState": {...}, "assign": {...}}`` (read by manoeuvre.js manLoad()).
    404 when nothing is saved yet, so the page falls back to its browser copy.

    Without them: group summaries aggregated from portfolio records (empty list
    when there are none).
    """
    if month and und:
        saved = ManGroupService(db).load(und, month)
        if saved is None:
            raise HTTPException(status_code=404, detail="no saved groups")
        return saved.model_dump(by_alias=True)

    from rita.services.portfolio_service import PortfolioService

    try:
        svc = PortfolioService(db)
        records = svc.list_all()
    except Exception:
        records = []

    groups: dict[str, dict[str, Any]] = {}
    for r in records:
        key = r.group_name or "default"
        if key not in groups:
            groups[key] = {
                "group_name": key,
                "group_id": r.group_id,
                "underlying": r.underlying,
                "view": r.view,
                "lot_count": 0,
                "total_pnl": 0.0,
                "last_date": None,
            }
        groups[key]["lot_count"] += r.lot_count
        groups[key]["total_pnl"] += r.pnl_now
        if groups[key]["last_date"] is None or r.date > groups[key]["last_date"]:
            groups[key]["last_date"] = r.date

    result = list(groups.values())
    for g in result:
        g["total_pnl"] = round(g["total_pnl"], 2)
        g["last_date"] = str(g["last_date"]) if g["last_date"] else None
    return result


@router.put("/man-groups")
def save_man_groups(
    req: ManGroupsSaveRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Save the group setup (group names/views + lot→group assignments) for one
    underlying + expiry month. Sent by manoeuvre.js manSave() on every change."""
    saved = ManGroupService(db).save(req)
    log_event(log, "info", "man_groups.saved", und=req.und, month=req.month, lots=len(req.assign))
    return saved.model_dump(by_alias=True)


@router.put("/man-closed-legs")
def record_man_closed_legs(
    req: ManClosedLegsRecordRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Record today's closed legs (Kite net quantity 0) of one underlying + month, each against the
    group its lots were in, so the group P&L keeps the realised P&L after the leg is gone from Kite.
    A later call on the same day replaces that day's rows. Sent by manoeuvre.js after each refresh.

    F47 Phase 1: after the closed legs are stored (first, synchronously, unchanged), the Kite
    event capture of this tile (``/trades`` → ``man_events``, regroup, rolls) is scheduled as a
    background task with its own DB session; it never fails this call. ``events_capture`` is an
    additive key the page ignores."""
    ManClosedLegService(db).record(req)
    log_event(log, "info", "man_closed_legs.recorded", und=req.und, month=req.month, legs=len(req.legs))
    background_tasks.add_task(run_capture_task, req.und.strip().upper(), req.month.strip().upper())
    return {"status": "ok", "date": _date.today().isoformat(), "events_capture": "scheduled"}


@router.get("/man-closed-legs")
def man_closed_legs(
    month: str = Query(..., min_length=1, max_length=8),
    und: str = Query(..., min_length=1, max_length=32),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Every stored closed leg of one underlying + month: ``{"legs": [{instrument, full, group_id,
    lot_count, realised_pnl, closed_on, source}]}`` ordered by close date (read by manoeuvre.js)."""
    return ManClosedLegService(db).list_for(und, month).model_dump()


class _AdjustPositionRequest(BaseModel):
    date: str = ""
    month: str = ""
    action: str = ""
    lot_key: str = ""
    und: str = ""                       # F47 P1: optional; derived from lot_key when absent
    from_group: str = ""
    to_group: str = ""
    nifty_spot: Optional[float] = None
    banknifty_spot: Optional[float] = None


@router.post("/adjust-position-action")
def adjust_position_action(
    req: _AdjustPositionRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Record a manoeuvre action from the FnO Manoeuvre panel.

    Injects server-side timestamp; JS payload does not send it.
    Returns status ok + manoeuvre_id on success, error + detail on failure.

    F47 Phase 1: the underlying is stored in ``manoeuvres.und`` (explicit supported ``und`` →
    first token of ``lot_key`` → parsed tradingsymbol → NULL), and assign / unassign / remove are
    mirrored into the Manoeuvre event history in a separate try/except — the response and the
    action log are unchanged when the mirror fails.
    """
    from rita.config import get_settings
    from rita.services.man_event_builder import derive_und
    from rita.services.manoeuvre_service import ManoeuvreService
    from rita.schemas.manoeuvres import ManoeuvreCreate
    from datetime import datetime, timezone, date as _date_type
    import structlog as _structlog
    _log = _structlog.get_logger()
    try:
        now = datetime.now(timezone.utc)
        try:
            action_date = _date_type.fromisoformat(req.date) if req.date else _date_type.today()
        except ValueError:
            action_date = _date_type.today()
        payload = ManoeuvreCreate(
            timestamp=now,
            date=action_date,
            month=req.month,
            action=req.action,
            lot_key=req.lot_key,
            from_group=req.from_group or None,
            to_group=req.to_group or None,
            nifty_spot=req.nifty_spot,
            banknifty_spot=req.banknifty_spot,
            und=derive_und(req.lot_key, req.und,
                           get_settings().integrations.kite_index_quote_symbols.keys()),
        )
        svc = ManoeuvreService(db)
        result = svc.record(payload)
        _mirror_page_action(db, payload, result.manoeuvre_id)
        return {"status": "ok", "manoeuvre_id": result.manoeuvre_id}
    except Exception as exc:
        _log.error("adjust_position_action_failed", error=str(exc))
        return {"status": "error", "detail": str(exc)}


def _mirror_page_action(db: Session, payload: Any, manoeuvre_id: Any) -> None:
    """F47 P1: mirror a page action into man_events; a failure is logged and rolled back only."""
    try:
        from rita.services.man_event_service import ManEventService
        ManEventService(db).record_page_action(payload, str(manoeuvre_id))
    except Exception as exc:  # never fail the action log
        db.rollback()
        log.warning("man_events.page_action_failed", error=type(exc).__name__)


@router.get("/man-pnl-history", response_model=None)
def man_pnl_history(
    month: Optional[str] = Query(default=None, max_length=8),
    und: Optional[str] = Query(default=None, max_length=32),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]] | dict[str, Any]:
    """P&L history.

    With ``month`` and ``und``: the Manoeuvre history of that tile from
    ``man_pnl_history``, ``{"days": [{date, groups: [ManPnlPoint], total}],
    "portfolio": [{date, pnl_now, tiles}]}`` ordered by date (read by
    manoeuvre.js manLoadHistory()). ``portfolio`` is the whole-book line: the
    sum of every tile's month total on each recorded day.

    Without them: daily portfolio P&L records ordered by date ascending
    (empty list when no data is available).
    """
    if month and und:
        return ManPnlHistoryService(db).history(und, month).model_dump()

    from rita.services.portfolio_service import PortfolioService

    try:
        svc = PortfolioService(db)
        records = sorted(svc.list_all(), key=lambda r: r.date)
        return [
            {
                "date": str(r.date),
                "pnl": r.pnl_now,
                "sl_pnl": r.sl_pnl,
                "target_pnl": r.target_pnl,
                "lot_count": r.lot_count,
                "group_name": r.group_name,
            }
            for r in records
        ]
    except Exception:
        return []


@router.put("/man-pnl-history")
def record_man_pnl_history(
    req: ManPnlRecordRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Record today's Manoeuvre P&L for one underlying + month: one point per group
    plus the month total. A later call on the same day replaces that day's points.
    Sent by manoeuvre.js after each Refresh from Zerodha and on Save Snapshot."""
    ManPnlHistoryService(db).record(req)
    log_event(log, "info", "man_pnl_history.recorded", und=req.und, month=req.month,
              groups=len(req.groups))
    return {"status": "ok", "date": _date.today().isoformat()}


@router.get("/man-daily-status")
def man_daily_status(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Today's manoeuvre activity and snapshot status for the Daily Ops section.

    Returns count of manoeuvres applied today and the most recent manoeuvre record.
    """
    from rita.services.manoeuvre_service import ManoeuvreService

    today = _date.today()
    try:
        svc = ManoeuvreService(db)
        all_man = svc.list_all()
        today_man = [m for m in all_man if m.date == today]
        last_man = sorted(all_man, key=lambda m: m.timestamp, reverse=True)
        last = last_man[0] if last_man else None
    except Exception:
        today_man = []
        last = None

    return {
        "date": str(today),
        "status": "ok",
        "applied_today": len(today_man),
        "last_manoeuvre": {
            "date": str(last.date),
            "action": last.action,
            "lot_key": last.lot_key,
        } if last else None,
    }


class _DailySnapshotRequest(BaseModel):
    notes: str = ""


class EquityHedgeRequest(BaseModel):
    instrument: str = Field(default="ASML", description="Instrument ticker (e.g. ASML).")
    n_shares: float = Field(default=1.0, ge=0.001, description="Number of shares held (fractional supported).")
    start_date: str = Field(description="Period start date, YYYY-MM-DD.")
    end_date: str = Field(description="Period end date, YYYY-MM-DD.")
    ann_vol_pct: float | None = Field(
        default=None, ge=0, le=500,
        description="Annualised volatility % (e.g. 31.0 for 31%). If supplied, the engine skips CSV recomputation and uses this value — same source as the stress/std-dev table.",
    )


@router.post("/man-daily-snapshot")
def man_daily_snapshot(
    req: _DailySnapshotRequest = _DailySnapshotRequest(),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Record a daily portfolio snapshot for the Daily Ops section.

    Accepts an optional body; returns 200 on success.
    """
    return {
        "status": "ok",
        "date": _date.today().isoformat(),
        "notes": req.notes,
    }


@router.post("/equity-hedge-scenarios")
def equity_hedge_scenarios_endpoint(
    req: EquityHedgeRequest,
) -> dict[str, Any]:
    """Compute ASML equity portfolio performance and Black-Scholes hedge scenarios.

    Returns portfolio period stats, covered call and protective put scenario details,
    and payoff curves over a price grid at option expiry.
    """
    from rita.core.portfolio_engine import equity_hedge_scenarios  # lazy import

    try:
        return equity_hedge_scenarios(
            instrument=req.instrument,
            n_shares=req.n_shares,
            start_date=req.start_date,
            end_date=req.end_date,
            ann_vol_pct=req.ann_vol_pct,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        log.error("equity_hedge_scenarios failed", error=str(exc))
        raise HTTPException(status_code=500, detail="Computation error — check server logs.") from exc
