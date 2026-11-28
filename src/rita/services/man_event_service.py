"""F47 Phase 1 — Manoeuvre event history service (capture, back-fill, page mirror, rolls).

Writers (all via existing write routes, never the Experience tier — ADR-001, PM R8):
  * ``capture_kite``        — Kite ``/trades`` of today, per tile, from the background task that
    ``PUT /api/v1/portfolio/man-closed-legs`` schedules (``man_event_capture.run_capture_task``);
  * ``ingest_console``      — F42 Console tradebook rows, after a successful tradebook import;
  * ``record_page_action``  — assign / unassign / remove from ``POST /adjust-position-action``.
Each writer finishes with ``regroup`` + ``detect_rolls`` and ONE commit.
Reader: ``list_events`` for ``GET /api/v1/experience/fno/manoeuvre/events`` (no commit).

Idempotency (R4): ``fill_key`` is UNIQUE. A Console row that matches a Kite row (same key, or same
day + trade id + side + qty) updates it (``console_confirmed``) instead of inserting; Kite never
overwrites a Console row's facts, it only fills empty context fields.

Realised P&L basis (review A1): FIFO over the instrument's stored fills at ACTUAL fill prices,
GROSS of charges; NULL when any matched opening unit has no stored fill (never estimated). The
``kite_positions`` closed legs keep Kite's own pnl basis, so a leg can differ by the charges /
Kite's averaging. ``order_history`` closed legs written here use the FIFO basis.

PERSONAL DATA: logs carry counts only — never symbols, prices, quantities or trade ids.
"""
from __future__ import annotations

from datetime import date, datetime, time
from typing import Any, Optional

import structlog
from sqlalchemy.orm import Session

from rita.config import get_settings
from rita.repositories.fno_import import FnoTradeRepo
from rita.repositories.fno_sample_files import SAMPLE_TRADE_ID_PREFIX
from rita.repositories.kite_session_file import IST
from rita.repositories.man_closed_leg import ManClosedLegRepository
from rita.repositories.man_event import ManEventRepository
from rita.repositories.man_group_assignment import ManGroupAssignmentRepository
from rita.repositories.man_pnl_history import ManPnlHistoryRepository
from rita.repositories.market_data import MarketDataCacheRepository
from rita.schemas.man_event import (
    ManEventCaptureResult,
    ManEventOut,
    ManEventSchema,
    ManEventsResponse,
)
from rita.schemas.manoeuvres import ManoeuvreCreate
from rita.services import man_event_builder as b
from rita.services.fno_manoeuvre_live_service import resolve_spot
from rita.services.fno_position_label import position_full_label
from rita.services.fno_symbol_parser import parse_symbol

log = structlog.get_logger()

SOURCE_KITE = "kite_trades"
SOURCE_CONSOLE = "console_import"
SOURCE_PAGE = "page"
SOURCE_DERIVED = "derived"

_TYPES = ("CE", "PE", "FUT")
_UNRESOLVED = ("pool", "split")
# Context fields Kite may fill on an existing row when they are still empty.
_CONTEXT_FIELDS = ("spot", "spot_basis", "dte", "expiry_date", "expiry_ym", "lot_size", "lots",
                   "group_pnl", "group_pnl_date", "exchange_order_id", "order_id")


def _norm(value: Optional[str]) -> str:
    return (value or "").strip().upper()


def _naive_ist(dt: datetime) -> datetime:
    return dt.astimezone(IST).replace(tzinfo=None) if dt.tzinfo else dt


def _iso_ist(dt: datetime) -> str:
    return dt.replace(tzinfo=IST).isoformat()


def _fill_time(t: dict[str, Any], fallback: datetime) -> datetime:
    """Kite fill time: fill_timestamp → exchange_timestamp → order_timestamp (naive IST)."""
    return (b.parse_ts(t.get("fill_timestamp")) or b.parse_ts(t.get("exchange_timestamp"))
            or b.parse_ts(t.get("order_timestamp")) or fallback)


def _lots(qty: Optional[int], lot_size: Optional[int]) -> Optional[float]:
    return round(qty / lot_size, 4) if qty is not None and lot_size else None


class ManEventService:
    def __init__(self, db: Session, today: Optional[date] = None) -> None:
        """``today`` (IST) decides which contract each month tile shows (code review C1);
        defaults to the IST date now. ``capture_kite`` uses the date of its ``now``."""
        self._db = db
        self._today = today or datetime.now(IST).date()
        self._first_import: dict[str, Optional[date]] = {}
        self._repo = ManEventRepository(db)
        self._closed = ManClosedLegRepository(db)
        self._groups = ManGroupAssignmentRepository(db)
        self._pnl = ManPnlHistoryRepository(db)
        self._market = MarketDataCacheRepository(db)
        self._trades = FnoTradeRepo(db)
        settings = get_settings()
        self._settings = settings
        self._cfg = settings.manoeuvre_history
        self._index_symbols = dict(settings.integrations.kite_index_quote_symbols)
        self._supported = list(self._index_symbols)
        self._calendars: dict[str, b.TradingCalendar] = {}
        self._pnl_rows: dict[tuple[str, str], list[Any]] = {}

    # ── small lookups ─────────────────────────────────────────────────────────
    def _config_lot_size(self, und: str) -> Optional[int]:
        cfg = getattr(self._settings.instruments, und.lower(), None)
        return getattr(cfg, "lot_size", None) if cfg is not None else None

    def _calendar(self, und: str) -> b.TradingCalendar:
        if und not in self._calendars:
            self._calendars[und] = b.TradingCalendar(self._market.existing_dates(und))
        return self._calendars[und]

    def _group_pnl(self, und: str, month: str, group_id: Optional[str],
                   day: date) -> tuple[Optional[float], Optional[date]]:
        """``man_pnl_history.pnl_now`` of the group on ``day``, else the latest earlier row."""
        if not group_id:
            return None, None
        key = (und, month)
        if key not in self._pnl_rows:
            self._pnl_rows[key] = self._pnl.list_for(und, month)
        best = None
        for r in self._pnl_rows[key]:
            if r.group_id == group_id and r.date <= day and (best is None or r.date > best.date):
                best = r
        return (best.pnl_now, best.date) if best is not None else (None, None)

    def _assign(self, und: str, month: str) -> dict[str, Any]:
        row = self._groups.get_by_und_month(und, month)
        return dict(row.assign or {}) if row is not None else {}

    # ── Kite capture ──────────────────────────────────────────────────────────
    @staticmethod
    def _kite_meta(ts: str, master: dict[str, dict[str, Any]]) -> dict[str, Any]:
        info = parse_symbol(ts)
        m = master.get(ts)
        m_exp = b.parse_day(m.get("expiry")) if m else None
        und = _norm((m.get("name") if m else None) or info.underlying)
        typ = (m.get("instrument_type") if m else None) or info.instrument_type
        ym = f"{m_exp.year:04d}-{m_exp.month:02d}" if m_exp else info.expiry_ym
        if typ == "FUT":
            strike = None
        elif m is not None and b.num(m.get("strike")) is not None:
            strike = b.num(m.get("strike"))
        else:
            strike = float(info.strike) if info.strike is not None else None
        return {"und": und, "type": typ, "ym": ym, "strike": strike,
                "expiry": m_exp or info.opt_expiry,
                "lot_size": (b.to_int(m.get("lot_size")) or None) if m else None}

    def capture_kite(self, und: str, month: str, bundle: Any, now: datetime) -> ManEventCaptureResult:
        """Store today's Kite fills of one tile (und + month), then regroup + detect rolls.

        ``bundle`` carries ``trades``, ``orders``, ``positions``, ``instruments``, ``quote``
        (``KiteResult``-like). A failed ``trades`` read skips the capture (reason + message)."""
        und, month = _norm(und), _norm(month)
        self._today = _naive_ist(now).date()
        if und not in self._supported or month not in b.MONTHS:
            return ManEventCaptureResult(reason="unsupported_tile",
                                         message=f"{und} {month} is not a Manoeuvre tile.")
        trades = getattr(bundle, "trades", None)
        if trades is None or not trades.ok or not isinstance(trades.data, list):
            rolls = self._maintain(und, month)
            self._repo.commit()
            return ManEventCaptureResult(
                rolls=rolls, reason=getattr(trades, "reason", None) or "kite_error",
                message=getattr(trades, "message", None) or "Kite trades unavailable.")

        def _ok_data(res: Any) -> Any:
            return res.data if res is not None and res.ok else None

        instruments = _ok_data(getattr(bundle, "instruments", None))
        master = {str(r.get("tradingsymbol")).upper(): r for r in instruments or []
                  if isinstance(r, dict) and _norm(r.get("name")) == und and r.get("tradingsymbol")}
        orders = _ok_data(getattr(bundle, "orders", None))
        orders_by_id = {str(o.get("order_id")): o for o in orders or []
                        if isinstance(o, dict) and o.get("order_id")}
        positions = _ok_data(getattr(bundle, "positions", None))
        net = positions.get("net") if isinstance(positions, dict) else None
        net_rows = [r for r in net or [] if isinstance(r, dict) and r.get("exchange") == "NFO"]
        positions_ok = isinstance(net, list)
        config_lot = self._config_lot_size(und)

        # Spot at capture: index quote → same-month future LTP → none.
        metas: dict[str, dict[str, Any]] = {}

        def meta(ts: str) -> dict[str, Any]:
            if ts not in metas:
                metas[ts] = self._kite_meta(ts, master)
            return metas[ts]

        fut_ltp = None
        for r in net_rows:
            md = meta(str(r.get("tradingsymbol") or "").upper())
            if md["und"] == und and md["type"] == "FUT" and b.tile_month(md["ym"]) == month:
                fut_ltp = fut_ltp or b.num(r.get("last_price"))
        spot_info = resolve_spot(self._index_symbols.get(und, ""), getattr(bundle, "quote", None),
                                 fut_ltp)
        spot = spot_info["spot"]
        spot_basis = {"index": "quote_at_capture", "future_proxy": "future_proxy"}.get(
            spot_info["spot_source"] or "")

        per_symbol: dict[str, list[dict[str, Any]]] = {}
        skipped = 0
        for t in trades.data:
            if not isinstance(t, dict) or t.get("exchange") != "NFO" or not t.get("tradingsymbol"):
                skipped += 1
                continue
            ts = str(t.get("tradingsymbol")).upper()
            md = meta(ts)
            if md["und"] not in self._supported or md["type"] not in _TYPES:
                skipped += 1
                continue
            if md["und"] != und or b.tile_month(md["ym"]) != month:
                continue                                   # another tile's task stores it
            per_symbol.setdefault(ts, []).append(t)

        now_naive = _naive_ist(now)
        captured = updated = 0
        for ts, rows in per_symbol.items():
            md = meta(ts)
            rows.sort(key=lambda t: (_fill_time(t, now_naive), str(t.get("trade_id") or "")))
            sym_net = [r for r in net_rows if str(r.get("tradingsymbol") or "").upper() == ts]
            baseline = sum(b.to_int(r.get("overnight_quantity")) or 0 for r in sym_net)
            final_net = sum(b.to_int(r.get("quantity")) or 0 for r in sym_net)
            running = baseline if positions_ok else 0
            lot_size = md["lot_size"] or config_lot
            opt_type = md["type"] if md["type"] != "FUT" else None
            full = position_full_label(und, opt_type, md["strike"], month)
            for i, t in enumerate(rows):
                qty = abs(b.to_int(t.get("quantity")) or 0)
                txn = _norm(t.get("transaction_type"))
                if qty == 0 or txn not in ("BUY", "SELL") or not t.get("trade_id"):
                    skipped += 1
                    continue
                ev_ts = _fill_time(t, now_naive)
                ev_date = ev_ts.date()
                key = b.fill_key(ev_date, ts, t.get("trade_id"))
                after = running + (qty if txn == "BUY" else -qty)
                notes: Optional[str] = None
                order = orders_by_id.get(str(t.get("order_id") or ""))
                if order is not None and _norm(order.get("status")) != "COMPLETE":
                    notes = b.add_note(notes, "partial_fill_order_open")
                if positions_ok and i == len(rows) - 1 and after != final_net:
                    notes = b.add_note(notes, "position_mismatch")
                for j, seg in enumerate(b.split_flip(running, after)):
                    row = {
                        "fill_key": key + (b.FLIP_SUFFIX if seg.flip_open else ""),
                        "source": SOURCE_KITE, "event_type": seg.event_type,
                        "event_ts": ev_ts, "event_date": ev_date, "underlying": und,
                        "expiry_month": month, "expiry_ym": md["ym"], "expiry_date": md["expiry"],
                        "instrument": ts, "full": full, "instrument_type": md["type"],
                        "strike": md["strike"], "txn": txn, "qty_units": seg.qty_units,
                        "lot_size": lot_size, "lots": _lots(seg.qty_units, lot_size),
                        "price": b.num(t.get("average_price")),
                        "position_before": seg.position_before,
                        "position_after": seg.position_after, "position_side": seg.position_side,
                        "anchor": positions_ok and i == 0 and j == 0,
                        "spot": spot, "spot_basis": spot_basis if spot is not None else None,
                        "dte": b.dte(md["expiry"], ev_date), "group_basis": "pool",
                        "trade_id": str(t.get("trade_id")),
                        "order_id": str(t.get("order_id")) if t.get("order_id") else None,
                        "exchange_order_id": (str(t.get("exchange_order_id"))
                                              if t.get("exchange_order_id") else None),
                        "notes": notes,
                    }
                    existing = self._repo.get_by_fill_key(row["fill_key"])
                    if existing is None:
                        captured += int(self._repo.insert_if_absent(row))
                    elif self._fill_context(existing, row):
                        updated += 1
                running = after
        for ts in per_symbol:
            self.resequence(ts)
        rolls = self._maintain(und, month)
        self._repo.commit()
        return ManEventCaptureResult(captured=captured, updated=updated, rolls=rolls, skipped=skipped)

    def _fill_context(self, existing: ManEventSchema, row: dict[str, Any]) -> bool:
        """Fill only empty context fields of an existing row (Kite never overwrites facts)."""
        fields = {k: row[k] for k in _CONTEXT_FIELDS
                  if getattr(existing, k) is None and row.get(k) is not None}
        self._repo.update_fields(existing.event_id, fields)
        return bool(fields)

    # ── Sequencing (types, positions, FIFO realised) ──────────────────────────
    def resequence(self, instrument: str) -> None:
        """Walk every stored fill of the instrument in (event_ts, fill_key) order and recompute
        event type, position before/after, side and FIFO realised P&L. Running position starts at
        0 and resets to ``position_before`` at each anchor row. A sign flip keeps a ``#flip`` row."""
        events = self._repo.list_for_instrument(instrument)
        fills: dict[str, list[ManEventSchema]] = {}
        for e in events:
            base = e.fill_key[:-len(b.FLIP_SUFFIX)] if e.fill_key.endswith(b.FLIP_SUFFIX) else e.fill_key
            fills.setdefault(base, []).append(e)
        order = list(fills)
        inputs: list[b.FillIn] = []
        mains: list[ManEventSchema] = []
        flips: list[Optional[ManEventSchema]] = []
        for k, base in enumerate(order):
            parts = fills[base]
            main = next((p for p in parts if p.fill_key == base), parts[0])
            flip = next((p for p in parts if p.fill_key == base + b.FLIP_SUFFIX), None)
            total = sum(p.qty_units or 0 for p in parts)
            signed = total if main.txn == "BUY" else -total
            inputs.append(b.FillIn(signed, main.price,
                                   main.position_before if main.anchor else None,
                                   history_start_unknown=k == 0 and self._starts_unknown(main)))
            mains.append(main)
            flips.append(flip)
        walked, flags = b.walk_fills_flagged(inputs)
        for main, flip, segs, unknown in zip(mains, flips, walked, flags):
            if not segs:
                continue
            seg0, r0 = segs[0]
            self._apply_segment(main, seg0, r0)
            notes = (b.add_note(main.notes, "opening_unknown") if unknown
                     else b.remove_note(main.notes, "opening_unknown"))
            if notes != main.notes:
                self._repo.update_fields(main.event_id, {"notes": notes})
            if len(segs) == 2:
                seg1, r1 = segs[1]
                if flip is not None:
                    self._apply_segment(flip, seg1, r1)
                else:
                    data = main.model_dump(exclude={"event_id", "recorded_at", "updated_at",
                                                    "roll_id", "roll_role"})
                    data.update(fill_key=main.fill_key + b.FLIP_SUFFIX, anchor=False,
                                event_type=seg1.event_type, qty_units=seg1.qty_units,
                                position_before=seg1.position_before,
                                position_after=seg1.position_after,
                                position_side=seg1.position_side, realised_pnl=r1,
                                lots=_lots(seg1.qty_units, main.lot_size))
                    self._repo.insert_if_absent(data)
            elif flip is not None:
                if flip.roll_id:
                    self._repo.delete_roll(flip.roll_id)
                self._repo.delete_event(flip.event_id)

    def _starts_unknown(self, first: ManEventSchema) -> bool:
        """Code review C3: the instrument's first stored fill may sit inside a position opened
        before any stored fill — no Kite anchor, and either not a Console row or a Console row on
        or before the user's first imported tradebook day."""
        if first.anchor:
            return False
        if first.source != SOURCE_CONSOLE or not first.user_id:
            return True
        uid = first.user_id
        if uid not in self._first_import:
            self._first_import[uid] = self._trades.coverage(uid)["first_date"]
        start = self._first_import[uid]
        return start is None or first.event_date <= start

    def _apply_segment(self, e: ManEventSchema, seg: b.Segment, realised: Optional[float]) -> None:
        want = {"event_type": seg.event_type, "qty_units": seg.qty_units,
                "position_before": seg.position_before, "position_after": seg.position_after,
                "position_side": seg.position_side, "realised_pnl": realised,
                "lots": _lots(seg.qty_units, e.lot_size)}
        self._repo.update_fields(e.event_id, {k: v for k, v in want.items() if getattr(e, k) != v})

    # ── Groups ────────────────────────────────────────────────────────────────
    def regroup(self, und: str, month: str, full: Optional[str] = None) -> int:
        """Re-resolve pool / split fill events of the tile (optionally one ``full``). Returns the
        number of events whose group changed."""
        und, month = _norm(und), _norm(month)
        fills = self._repo.list_fills(und, month)
        if not fills:
            return 0
        assign = self._assign(und, month)
        closed: dict[tuple[date, str], list[Optional[str]]] = {}
        for c in self._closed.list_for(und, month):
            closed.setdefault((c.closed_on, c.instrument), []).append(c.group_id)
        cycle: dict[str, list[Optional[str]]] = {}
        changed = 0
        for e in fills:
            instr = e.instrument or e.full
            # Code review C1: today's group assignments belong to the contract the tile shows
            # now; a fill of another year's contract never takes a group from them.
            live = b.is_live_contract(e.expiry_ym, month, self._today)
            if e.event_type == b.OPEN:
                cycle[instr] = []
            group = e.group_id
            if e.group_basis in _UNRESOLVED and (full is None or e.full == full):
                biggest = max(abs(e.position_before or 0), abs(e.position_after or 0))
                lots_in_pos = max(1, round(biggest / e.lot_size)) if e.lot_size and biggest else None
                res = b.resolve_group(
                    e.event_type, e.full, inherited=cycle.get(instr, []),
                    closed_leg_groups=closed.get((e.event_date, instr), []),
                    assign=assign if live else {}, lots_in_position=lots_in_pos)
                if (res.group_id, res.basis, res.candidates) != (
                        e.group_id, e.group_basis, e.group_candidates):
                    gp, gpd = self._group_pnl(und, month, res.group_id, e.event_date)
                    self._repo.update_fields(e.event_id, {
                        "group_id": res.group_id, "group_basis": res.basis,
                        "group_candidates": res.candidates, "group_pnl": gp,
                        "group_pnl_date": gpd})
                    changed += 1
                group = res.group_id
            if e.event_type in (b.OPEN, b.ADD):
                cycle.setdefault(instr, []).append(group)
        return changed

    # ── Rolls ─────────────────────────────────────────────────────────────────
    def detect_rolls(self, und: str, month: str) -> int:
        """Validate stored rolls (drop any whose members changed), then pair free closes and
        opens. Returns the number of new roll rows."""
        und, month = _norm(und), _norm(month)
        window = self._cfg.roll_window_trading_days
        cal = self._calendar(und)
        by_id = {e.event_id: e for e in self._repo.list_for(und, month)}
        for r in self._repo.list_rolls(und, month):
            c, o = by_id.get(r.roll_close_event_id or ""), by_id.get(r.roll_open_event_id or "")
            valid = (c is not None and o is not None and b.roll_compatible(c, o)
                     and c.group_id == r.group_id and c.roll_id == r.event_id
                     and o.roll_id == r.event_id
                     and cal.between(c.event_date, o.event_date)[0] <= window)
            if not valid:
                self._repo.delete_roll(r.event_id)
        new = 0
        for p in b.pair_rolls(self._repo.list_roll_candidates(und, month), cal.between, window):
            c, o = p.close, p.open
            later = o if (o.event_ts, o.fill_key) >= (c.event_ts, c.fill_key) else c
            shift = (round(o.strike - c.strike, 2)
                     if o.instrument_type != "FUT" and o.strike is not None and c.strike is not None
                     else None)
            key = b.roll_fill_key(c.fill_key, o.fill_key)
            inserted = self._repo.insert_if_absent({
                "fill_key": key, "source": SOURCE_DERIVED, "event_type": b.ROLL,
                "event_ts": later.event_ts, "event_date": later.event_date, "underlying": und,
                "expiry_month": month, "expiry_ym": o.expiry_ym, "expiry_date": o.expiry_date,
                "instrument": None, "full": o.full, "instrument_type": o.instrument_type,
                "strike": o.strike, "position_side": o.position_side, "lots": o.lots,
                "lot_size": o.lot_size, "group_id": c.group_id, "group_basis": o.group_basis,
                "spot": later.spot, "spot_basis": later.spot_basis, "dte": later.dte,
                "group_pnl": later.group_pnl, "group_pnl_date": later.group_pnl_date,
                "roll_close_event_id": c.event_id, "roll_open_event_id": o.event_id,
                "roll_trading_days": p.trading_days, "roll_window_basis": p.basis,
                "roll_strike_shift": shift,
            })
            roll = self._repo.get_by_fill_key(key)
            if roll is None:
                continue
            new += int(inserted)
            self._repo.update_fields(c.event_id, {"roll_id": roll.event_id, "roll_role": "close"})
            self._repo.update_fields(o.event_id, {"roll_id": roll.event_id, "roll_role": "open"})
        return new

    def _maintain(self, und: str, month: str) -> int:
        self.regroup(und, month)
        return self.detect_rolls(und, month)

    # ── F42 Console back-fill ─────────────────────────────────────────────────
    def ingest_console(self, user_id: str, period_from: Optional[date],
                       period_to: Optional[date]) -> ManEventCaptureResult:
        """Turn the user's tradebook fills up to ``period_to`` into events (R4, R5), then
        resequence, regroup, fine-tune ``man_closed_legs`` and detect rolls. One commit.

        ``period_from`` is kept for the caller's signature: earlier imported fills are read too
        (already-stored ones are skipped by key), so a cycle opened before this file is complete
        (code review C3). Fills of a contract other than the one the tile shows today are stored
        as history only: no closed leg, no group from today's assignments (code review C1)."""
        if not self._cfg.console_backfill_enabled:
            return ManEventCaptureResult(reason="disabled", message="Console back-fill is off.")
        if self._cfg.console_user_ids and user_id not in self._cfg.console_user_ids:
            return ManEventCaptureResult(reason="user_not_enabled",
                                         message="Console back-fill is limited to other users.")
        captured = updated = skipped = 0
        touched_instr: set[str] = set()
        touched_tiles: set[tuple[str, str]] = set()
        touched_keys: set[str] = set()
        # Code review C3: read every stored fill up to the end of the period (earlier imports
        # included; already-stored rows are skipped by their key) so cycles start where they did.
        for r in self._trades.fills_in_period(user_id, None, period_to):
            trade_id = str(r.trade_id or "")
            und = _norm(r.underlying)
            typ = _norm(r.instrument_type)
            if (not trade_id or trade_id.startswith(SAMPLE_TRADE_ID_PREFIX)
                    or und not in self._supported or typ not in _TYPES
                    or r.parse_status == "unparsed"):
                skipped += 1
                continue
            expiry = r.expiry_date or r.opt_expiry
            ym = r.expiry_ym or (f"{expiry.year:04d}-{expiry.month:02d}" if expiry else None)
            month = b.tile_month(ym)
            qty = abs(int(r.quantity or 0))
            txn = "BUY" if _norm(r.trade_type) == "BUY" else "SELL" if _norm(r.trade_type) == "SELL" else ""
            if month is None or qty == 0 or not txn:
                skipped += 1
                continue
            sym = _norm(r.symbol)
            strike = float(r.strike) if typ != "FUT" and r.strike is not None else None
            full = position_full_label(und, typ if typ != "FUT" else None, strike, month)
            key = b.fill_key(r.trade_date, sym, trade_id)
            ev_ts = r.order_execution_time or datetime.combine(r.trade_date, time())
            price = b.num(r.price)
            existing = (self._repo.get_by_fill_key(key)
                        or self._repo.find_same_fill(r.trade_date, trade_id, txn, qty))
            if existing is not None:
                touched_keys.add(existing.fill_key)
                touched_instr.add(existing.instrument or sym)
                touched_tiles.add((existing.underlying, existing.expiry_month))
                if existing.source == SOURCE_CONSOLE:
                    continue                                   # re-import: nothing new
                if self._confirm(existing, user_id, qty, price, r.order_execution_time):
                    updated += 1
                continue
            lot_size = self._config_lot_size(und)
            closes = self._market.find_closes(und, r.trade_date, r.trade_date)
            spot = closes[0][1] if closes else None
            inserted = self._repo.insert_if_absent({
                "fill_key": key, "source": SOURCE_CONSOLE, "user_id": user_id,
                "event_type": b.OPEN, "event_ts": ev_ts, "event_date": r.trade_date,
                "underlying": und, "expiry_month": month, "expiry_ym": ym, "expiry_date": expiry,
                "instrument": sym, "full": full, "instrument_type": typ, "strike": strike,
                "txn": txn, "qty_units": qty, "lot_size": lot_size, "lots": _lots(qty, lot_size),
                "price": price, "spot": spot, "spot_basis": "daily_close" if spot is not None else None,
                "dte": b.dte(expiry, r.trade_date), "group_basis": "pool",
                "trade_id": trade_id, "order_id": str(r.order_id) if r.order_id else None,
            })
            captured += int(inserted)
            touched_keys.add(key)
            touched_instr.add(sym)
            touched_tiles.add((und, month))
        for instr in sorted(touched_instr):
            self.resequence(instr)
        rolls = legs = unknown = 0
        for und, month in sorted(touched_tiles):
            self.regroup(und, month)
            n, u = self.fine_tune_closed_legs(und, month, touched_keys)
            legs += n
            unknown += u
            rolls += self.detect_rolls(und, month)
        self._repo.commit()
        log.info("man_events.console_ingested", captured=captured, updated=updated,
                 skipped=skipped, rolls=rolls, closed_legs_added=legs,
                 closed_legs_skipped_unknown_cost=unknown)
        return ManEventCaptureResult(captured=captured, updated=updated, rolls=rolls, skipped=skipped)

    def _confirm(self, existing: ManEventSchema, user_id: str, qty: int, price: Optional[float],
                 exec_ts: Optional[datetime]) -> bool:
        """A Console row matched a Kite row: mark it confirmed; the tradebook (the settled record)
        overwrites price / quantity / time where they differ; live context is kept."""
        fields: dict[str, Any] = {}
        if not existing.console_confirmed:
            fields["console_confirmed"] = True
        if existing.user_id is None:
            fields["user_id"] = user_id
        if price is not None and (existing.price is None or abs(existing.price - price) > 1e-6):
            fields["price"] = price
            fields["notes"] = b.add_note(existing.notes, "console_price_differs")
        flip = self._repo.get_by_fill_key(existing.fill_key + b.FLIP_SUFFIX)
        flip_qty = (flip.qty_units or 0) if flip is not None else 0
        if (existing.qty_units or 0) + flip_qty != qty and qty > flip_qty:
            fields["qty_units"] = qty - flip_qty
        if exec_ts is not None and exec_ts != existing.event_ts and exec_ts.date() == existing.event_date:
            fields["event_ts"] = exec_ts
        self._repo.update_fields(existing.event_id, fields)
        return bool(fields)

    def fine_tune_closed_legs(self, und: str, month: str, keys: set[str]) -> tuple[int, int]:
        """Per Console ``close`` event: add an ``order_history`` closed leg unless one already
        exists for that day / the next trading day (no double count) or the cost is unknown.
        Returns (added, skipped_unknown_cost)."""
        cal = self._calendar(und)
        added = unknown = 0
        cache: dict[str, list[ManEventSchema]] = {}
        for e in self._repo.list_fills(und, month):
            base = e.fill_key[:-len(b.FLIP_SUFFIX)] if e.fill_key.endswith(b.FLIP_SUFFIX) else e.fill_key
            if e.event_type != b.CLOSE or base not in keys or not e.instrument:
                continue
            if not b.is_live_contract(e.expiry_ym, month, self._today):
                continue       # C1: man_closed_legs has no year; never feed another year's leg
            if self._closed.exists_near(und, month, e.instrument, e.event_date,
                                        cal.next_day(e.event_date)):
                continue
            if e.instrument not in cache:
                cache[e.instrument] = self._repo.list_for_instrument(e.instrument)
            seq = cache[e.instrument]
            idx = next((i for i, x in enumerate(seq) if x.event_id == e.event_id), None)
            if idx is None:
                continue
            cycle = [e]
            for x in reversed(seq[:idx]):
                if x.event_type == b.OPEN:
                    break
                if x.event_type in (b.REDUCE, b.CLOSE):
                    cycle.append(x)
            if any(x.realised_pnl is None for x in cycle):
                unknown += 1
                continue
            units = sum(x.qty_units or 0 for x in cycle)
            lot_size = e.lot_size or self._config_lot_size(und)
            lot_count = max(1, round(units / lot_size)) if lot_size else 1
            if self._closed.insert_order_history({
                "closed_on": e.event_date, "underlying": und, "expiry_month": month,
                "instrument": e.instrument, "full": e.full, "group_id": e.group_id,
                "lot_count": lot_count,
                "realised_pnl": round(sum(x.realised_pnl or 0.0 for x in cycle), 2),
            }):
                added += 1
        return added, unknown

    # ── Page action mirror ────────────────────────────────────────────────────
    def record_page_action(self, payload: ManoeuvreCreate, manoeuvre_id: str,
                           now: Optional[datetime] = None) -> bool:
        """Mirror an assign / unassign / remove action into the history. False when not mirrored
        (other action, unknown underlying or month)."""
        action = (payload.action or "").strip().lower()
        und, month = _norm(payload.und), _norm(payload.month)
        if action not in b.PAGE_ACTIONS or und not in self._supported or month not in b.MONTHS:
            return False
        lot_key = payload.lot_key or ""
        full = lot_key.rsplit("_L", 1)[0] if "_L" in lot_key else lot_key
        if not full:
            return False
        ev_ts = _naive_ist(now or datetime.now(IST))
        group = payload.to_group if action == "assign" else payload.from_group
        spot = getattr(payload, f"{und.lower()}_spot", None)
        ref = next((e for e in self._repo.list_for(und, month)
                    if e.full == full and e.expiry_date is not None), None)
        expiry = ref.expiry_date if ref is not None else None
        gp, gpd = self._group_pnl(und, month, group, ev_ts.date())
        self._repo.insert_if_absent({
            "fill_key": f"page|{manoeuvre_id}", "source": SOURCE_PAGE, "event_type": action,
            "event_ts": ev_ts, "event_date": ev_ts.date(), "underlying": und,
            "expiry_month": month, "expiry_ym": ref.expiry_ym if ref is not None else None,
            "expiry_date": expiry, "full": full, "lot_key": lot_key,
            "instrument_type": ref.instrument_type if ref is not None else None,
            "strike": ref.strike if ref is not None else None, "lots": 1.0,
            "group_id": group or None, "group_basis": "page",
            "from_group": payload.from_group or None, "to_group": payload.to_group or None,
            "spot": spot, "spot_basis": "page" if spot is not None else None,
            "dte": b.dte(expiry, ev_ts.date()), "group_pnl": gp, "group_pnl_date": gpd,
        })
        self.regroup(und, month, full=full)
        self.detect_rolls(und, month)
        self._repo.commit()
        return True

    # ── Read (Experience tier; no commit) ─────────────────────────────────────
    def list_events(self, und: str, month: str, ym: Optional[str] = None,
                    group: Optional[str] = None, types: Optional[list[str]] = None) -> ManEventsResponse:
        und, month = _norm(und), _norm(month)
        pool = (group or "").strip().lower() == "pool"
        rows = self._repo.list_for(und, month, ym=ym or None,
                                   group_id=None if pool else (group or None), pool=pool)
        if types:
            wanted = {t.strip().lower() for t in types if t.strip()}
            rows = [r for r in rows if r.event_type in wanted]
        events = [self._out(r) for r in rows]
        return ManEventsResponse(und=und, month=month, ym=ym or None, group=group or None,
                                 count=len(events), events=events)

    @staticmethod
    def _out(r: ManEventSchema) -> ManEventOut:
        data = r.model_dump(include=set(ManEventOut.model_fields))
        data.update(
            event_ts=_iso_ist(r.event_ts), event_date=r.event_date.isoformat(),
            expiry_date=r.expiry_date.isoformat() if r.expiry_date else None,
            group_pnl_date=r.group_pnl_date.isoformat() if r.group_pnl_date else None,
        )
        return ManEventOut(**data)
