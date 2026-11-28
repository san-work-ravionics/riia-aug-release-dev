"""F46 Phase 2 — pure builder for the Manoeuvre live view (no I/O, no settings, no clock).

``build_manoeuvre_live_payload`` turns three Phase 1 ``KiteResult`` values (positions, the NFO
instruments master and the index quote) into a ``ManoeuvreLiveResponse`` for one underlying and
one expiry month. The route (``api/experience/fno_manoeuvre_live.py``) does the Kite calls and
passes everything in, so this module can be tested with plain in-memory inputs.

Rules (Architect design, run 20261128-1024):
  * month → year (R4): a month earlier than today's month is next year; the current month stays
    the current year even after its expiry has passed.
  * P&L now is Kite's own ``pnl`` (never recomputed); ``avg`` is Kite's ``average_price`` (R2).
  * P&L at expiry per open leg (R5) = ``pnl + q × (intrinsic − last_price)``, q signed in units;
    intrinsic CE ``max(0, S−K)``, PE ``max(0, K−S)``, FUT ``S``. Lot size is never applied.
  * lot size (R6): Kite master row → master FUT row of und+ym → another resolved leg of the same
    und+ym → the configured instrument lot size → null + note. Never hardcoded.
  * ``full`` comes only from ``position_full_label`` (R3, lotKey parity with DB rows).
"""
from __future__ import annotations

import math
from datetime import date, datetime
from typing import Any, Optional

from rita.schemas.fno_manoeuvre_live import (
    ManoeuvreLiveClosedLeg,
    ManoeuvreLiveLeg,
    ManoeuvreLiveResponse,
    ManoeuvreLiveTotals,
)
from rita.services.fno_position_label import position_full_label
from rita.services.fno_symbol_parser import parse_symbol

REASON_UNSUPPORTED = "unsupported_underlying"
REASON_NO_CONTRACT = "no_contract"
REASON_KITE_ERROR = "kite_error"

_MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
_TYPES = ("CE", "PE", "FUT")


# ── Small pure helpers ────────────────────────────────────────────────────────

def _num(x: Any) -> Optional[float]:
    """Finite float or None (Kite sends numbers; tolerate strings and junk)."""
    if x is None or isinstance(x, bool):
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _int(x: Any) -> Optional[int]:
    v = _num(x)
    return int(v) if v is not None else None


def _parse_date(x: Any) -> Optional[date]:
    if isinstance(x, date) and not isinstance(x, datetime):
        return x
    if isinstance(x, str) and len(x) >= 10:
        try:
            return date.fromisoformat(x[:10])
        except ValueError:
            return None
    return None


def resolve_expiry_ym(expiry_month: int, today: date) -> tuple[int, str]:
    """(year, "YYYY-MM"). Earlier month → next year; current month → this year (even post-expiry)."""
    year = today.year + 1 if expiry_month < today.month else today.year
    return year, f"{year:04d}-{expiry_month:02d}"


def monthly_expiry_date(instrument_rows: list[dict[str, Any]], underlying: str, ym: str) -> Optional[date]:
    """Latest CE/PE expiry of ``underlying`` in ``ym`` (the monthly contract), or None."""
    best: Optional[date] = None
    for r in instrument_rows:
        if r.get("name") != underlying or r.get("instrument_type") not in ("CE", "PE"):
            continue
        d = _parse_date(r.get("expiry"))
        if d is not None and f"{d.year:04d}-{d.month:02d}" == ym and (best is None or d > best):
            best = d
    return best


def intrinsic(option_type: str, strike: Optional[float], spot: Optional[float]) -> Optional[float]:
    if spot is None:
        return None
    if option_type == "FUT":
        return spot
    if strike is None:
        return None
    if option_type == "CE":
        return max(0.0, spot - strike)
    if option_type == "PE":
        return max(0.0, strike - spot)
    return None


def leg_pnl_at_expiry(pnl: Optional[float], quantity: int, intr: Optional[float],
                      ltp: Optional[float]) -> Optional[float]:
    """Kite pnl now + the move from LTP to intrinsic, q signed units (lot size never applied)."""
    if pnl is None or intr is None or ltp is None:
        return None
    return round(pnl + quantity * (intr - ltp), 2)


def resolve_spot(index_symbol: str, quote: Any, fut_ltp: Optional[float]) -> dict[str, Any]:
    """Index LTP → same-month FUT LTP (``future_proxy``) → none."""
    out: dict[str, Any] = {"spot": None, "spot_source": None, "spot_symbol": None,
                           "spot_reason": None, "spot_message": None}
    if quote is not None and quote.ok:
        row = quote.data.get(index_symbol) if isinstance(quote.data, dict) else None
        lp = _num(row.get("last_price")) if isinstance(row, dict) else None
        if lp is not None and lp > 0:
            out.update(spot=lp, spot_source="index", spot_symbol=index_symbol)
            return out
        out.update(spot_reason=REASON_KITE_ERROR, spot_message="The index quote had no price.")
    elif quote is not None:
        out.update(spot_reason=quote.reason, spot_message=quote.message)
    else:
        out.update(spot_reason=REASON_KITE_ERROR, spot_message="The index quote was not requested.")
    if fut_ltp is not None and fut_ltp > 0:
        out.update(spot=fut_ltp, spot_source="future_proxy")
    return out


# ── Builder ───────────────────────────────────────────────────────────────────

def _base(underlying: str, expiry_month: int, fetched_at: datetime, **kw: Any) -> ManoeuvreLiveResponse:
    return ManoeuvreLiveResponse(underlying=underlying, expiry_month=expiry_month,
                                 fetched_at=fetched_at.isoformat(), **kw)


def _merge_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Merge Kite net rows of one tradingsymbol (e.g. NRML + MIS)."""
    q = sum(_int(r.get("quantity")) or 0 for r in rows)
    pnls = [_num(r.get("pnl")) for r in rows]
    pnl = None if any(p is None for p in pnls) else round(sum(pnls), 2)  # type: ignore[arg-type]
    sign = 1 if q > 0 else -1 if q < 0 else 0
    w_sum = w_px = 0.0
    for r in rows:
        rq = _int(r.get("quantity")) or 0
        px = _num(r.get("average_price"))
        if sign and rq * sign > 0 and px is not None:
            w_sum += abs(rq)
            w_px += abs(rq) * px
    avg = round(w_px / w_sum, 4) if w_sum else _num(rows[0].get("average_price"))
    ltp = next((v for v in (_num(r.get("last_price")) for r in rows) if v is not None), None)
    close = next((v for v in (_num(r.get("close_price")) for r in rows) if v is not None), None)
    product = "+".join(sorted({str(r.get("product") or "") for r in rows} - {""}))
    return {"q": q, "pnl": pnl, "avg": avg, "ltp": ltp, "close": close, "product": product}


def build_manoeuvre_live_payload(
    *,
    underlying: str,
    expiry_month: int,
    today: date,
    fetched_at: datetime,
    index_symbol: Optional[str],
    positions: Any,
    instruments: Any = None,
    quote: Any = None,
    config_lot_size: Optional[int] = None,
) -> ManoeuvreLiveResponse:
    """Build the live view. ``positions`` / ``instruments`` / ``quote`` are ``KiteResult``-like
    (``ok``, ``data``, ``reason``, ``message``); ``config_lot_size`` is the configured lot size of
    ``underlying`` (last step of the lot-size chain), or None."""
    und = underlying.upper()
    if index_symbol is None:
        return _base(und, expiry_month, fetched_at, available=False, reason=REASON_UNSUPPORTED,
                     message=f"{und} is not supported by the live view.")
    if positions is None or not positions.ok:
        return _base(und, expiry_month, fetched_at, available=False,
                     reason=getattr(positions, "reason", None) or REASON_KITE_ERROR,
                     message=getattr(positions, "message", None) or "Kite positions unavailable.")

    notes: list[str] = []
    _, ym = resolve_expiry_ym(expiry_month, today)
    exp = _MONTHS[expiry_month - 1]

    # ── Instruments master (optional) ──
    master: dict[str, dict[str, Any]] = {}
    expiry_date: Optional[date] = None
    master_has_option = False
    fut_lot: Optional[int] = None
    instruments_ok = instruments is not None and instruments.ok and isinstance(instruments.data, list)
    if instruments_ok:
        rows = [r for r in instruments.data if isinstance(r, dict) and r.get("name") == und]
        master = {str(r.get("tradingsymbol")): r for r in rows if r.get("tradingsymbol")}
        expiry_date = monthly_expiry_date(rows, und, ym)
        master_has_option = expiry_date is not None
        for r in rows:
            d = _parse_date(r.get("expiry"))
            if r.get("instrument_type") == "FUT" and d is not None and f"{d.year:04d}-{d.month:02d}" == ym:
                fut_lot = _int(r.get("lot_size")) or None
        if expiry_date is None:
            notes.append(f"No {und} option contract found for {exp} {ym[:4]} in the Kite instruments list.")
    else:
        msg = getattr(instruments, "message", None) if instruments is not None else None
        notes.append("Kite instruments list unavailable; expiry date and lot sizes may be missing"
                     + (f" ({msg})" if msg else "") + ".")

    # ── Kite net rows of this und + month ──
    net = positions.data.get("net") if isinstance(positions.data, dict) else None
    grouped: dict[str, list[dict[str, Any]]] = {}
    meta: dict[str, dict[str, Any]] = {}
    for r in net if isinstance(net, list) else []:
        if not isinstance(r, dict) or r.get("exchange") != "NFO":
            continue
        ts = str(r.get("tradingsymbol") or "")
        if not ts:
            continue
        if ts not in meta:
            info = parse_symbol(ts)
            m = master.get(ts)
            m_exp = _parse_date(m.get("expiry")) if m else None
            leg_und = (m.get("name") if m else None) or info.underlying
            leg_type = (m.get("instrument_type") if m else None) or info.instrument_type
            leg_ym = f"{m_exp.year:04d}-{m_exp.month:02d}" if m_exp else info.expiry_ym
            strike = _num(m.get("strike")) if m and leg_type != "FUT" else (
                float(info.strike) if info.strike is not None else None)
            meta[ts] = {
                "und": leg_und, "type": leg_type, "ym": leg_ym,
                "strike": strike if leg_type != "FUT" else None,
                "expiry": m_exp or info.opt_expiry,
                "weekly_symbol": info.opt_expiry is not None,
                "lot_size": (_int(m.get("lot_size")) or None) if m else None,
            }
        md = meta[ts]
        if md["und"] != und or md["ym"] != ym or md["type"] not in _TYPES:
            continue
        grouped.setdefault(ts, []).append(r)

    merged = {ts: _merge_rows(rs) for ts, rs in grouped.items()}

    # ── Closed today (q = 0 after merge) → booked + listed (the page stores them per group) ──
    booked = 0.0
    closed = 0
    closed_legs: list[ManoeuvreLiveClosedLeg] = []
    for ts, mg in merged.items():
        if mg["q"] == 0:
            closed += 1
            md = meta[ts]
            closed_legs.append(ManoeuvreLiveClosedLeg(
                instrument=ts,
                full=position_full_label(und, md["type"] if md["type"] != "FUT" else None,
                                         md["strike"], exp),
                und=und, exp=exp, type=md["type"], strike=md["strike"], pnl=mg["pnl"],
                product=mg["product"],
                expiry_date=md["expiry"].isoformat() if md["expiry"] else "",
            ))
            if mg["pnl"] is None:
                notes.append(f"{ts}: Kite gave no P&L for this closed leg; left out of booked today.")
            else:
                booked += mg["pnl"]
    open_ts = [ts for ts, mg in merged.items() if mg["q"] != 0]

    if instruments_ok and not master_has_option and not open_ts and not closed:
        return _base(und, expiry_month, fetched_at, available=False, reason=REASON_NO_CONTRACT,
                     message=f"No {und} {exp} {ym[:4]} contract on Kite.", expiry_ym=ym, exp=exp,
                     notes=notes)

    # ── Spot ──
    fut_ltp = next((merged[ts]["ltp"] for ts in merged if meta[ts]["type"] == "FUT"
                    and merged[ts]["ltp"] is not None), None)
    spot_info = resolve_spot(index_symbol, quote, fut_ltp)
    spot = spot_info["spot"]
    if spot_info["spot_source"] == "future_proxy":
        notes.append(f"Spot is the {exp} future price (index quote unavailable); it includes the "
                     "futures basis.")
    elif spot is None:
        notes.append("No spot price (index quote and same-month future unavailable); P&L at expiry "
                     "cannot be computed.")

    # ── Lot size chain (R6). Kite's instruments master is the source of truth for NSE lot sizes
    #    (project.md §2 lot-size note: never hardcode; series can differ by month). ──
    resolved_lot = next((meta[ts]["lot_size"] for ts in merged if meta[ts]["lot_size"]), None)
    lot_from_config = False

    def _lot_for(ts: str) -> Optional[int]:
        nonlocal lot_from_config
        if meta[ts]["lot_size"]:
            return meta[ts]["lot_size"]
        if fut_lot:
            return fut_lot
        if resolved_lot:
            return resolved_lot
        if config_lot_size:
            lot_from_config = True
            return int(config_lot_size)
        return None

    # ── Legs ──
    legs: list[ManoeuvreLiveLeg] = []
    exp_values: list[Optional[float]] = []
    pnl_now = 0.0
    lot_missing = False
    for ts in open_ts:
        md, mg = meta[ts], merged[ts]
        q = mg["q"]
        lot = _lot_for(ts)
        lot_missing = lot_missing or lot is None
        intr = intrinsic(md["type"], md["strike"], spot)
        pexp = leg_pnl_at_expiry(mg["pnl"], q, intr, mg["ltp"])
        if mg["pnl"] is None or mg["ltp"] is None:
            notes.append(f"{ts}: Kite gave no P&L or LTP; P&L at expiry not computed"
                         + (" and the leg is left out of P&L now." if mg["pnl"] is None else "."))
        if mg["pnl"] is not None:
            pnl_now += mg["pnl"]
        exp_values.append(pexp)
        close = mg["close"]
        chg = round((mg["ltp"] - close) / close * 100, 2) if close and mg["ltp"] is not None else 0.0
        opt_type = md["type"] if md["type"] != "FUT" else None
        legs.append(ManoeuvreLiveLeg(
            instrument=ts,
            full=position_full_label(und, opt_type, md["strike"], exp),
            und=und, exp=exp, type=md["type"], strike=md["strike"],
            side="Short" if q < 0 else "Long", qty=abs(q), quantity=q,
            avg=mg["avg"], ltp=mg["ltp"], chg=chg, pnl=mg["pnl"],
            pnl_at_expiry=pexp, intrinsic=round(intr, 2) if intr is not None else None,
            lot_size=lot, lots=max(1, round(abs(q) / lot)) if lot else None,
            expiry_date=md["expiry"].isoformat() if md["expiry"] else "",
            product=mg["product"],
        ))
    if lot_from_config:
        notes.append(f"Lot size taken from the RITA config for {und} (not in the Kite instruments list).")
    if lot_missing:
        notes.append("Lot size unknown for some legs; each is shown as one lot.")

    # ── Weekly/monthly collision on `full` (A4): monthly keeps the exact string ──
    by_full: dict[str, list[ManoeuvreLiveLeg]] = {}
    for leg in legs:
        by_full.setdefault(leg.full, []).append(leg)
    for full, same in by_full.items():
        if len(same) < 2:
            continue
        monthly = next((lg for lg in same if expiry_date and lg.expiry_date == expiry_date.isoformat()),
                       next((lg for lg in same if not meta[lg.instrument]["weekly_symbol"]), None))
        for lg in same:
            if lg is monthly:
                continue
            dd = lg.expiry_date[8:10] if lg.expiry_date else lg.instrument
            lg.full = f"{full} W{dd}"
        notes.append(f"{full}: weekly and monthly legs share a label; weekly legs get a 'W<day>' suffix "
                     "(group assignments saved on them before do not carry over).")

    legs.sort(key=lambda lg: (lg.type != "FUT", lg.strike or 0.0, lg.type != "CE"))

    pnl_exp_total = None if any(v is None for v in exp_values) else round(sum(exp_values), 2)  # type: ignore[arg-type]
    pnl_now = round(pnl_now, 2)
    booked = round(booked, 2)
    totals = ManoeuvreLiveTotals(
        pnl_now=pnl_now, pnl_at_expiry=pnl_exp_total, booked_today=booked,
        open_legs=len(legs), closed_legs=closed, month_pnl_now=round(pnl_now + booked, 2),
        month_pnl_at_expiry=round(pnl_exp_total + booked, 2) if pnl_exp_total is not None else None,
    )
    dte = max(0, (expiry_date - today).days) if expiry_date else None
    return _base(
        und, expiry_month, fetched_at, available=True, expiry_ym=ym, exp=exp,
        expiry_date=expiry_date.isoformat() if expiry_date else None, dte=dte,
        legs=legs, closed_legs=sorted(closed_legs, key=lambda c: c.instrument), totals=totals,
        notes=notes, **spot_info,
    )
