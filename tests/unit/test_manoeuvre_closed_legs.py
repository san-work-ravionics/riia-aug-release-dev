"""Unit tests — Manoeuvre closed legs (2026-11-28).

An exited leg stays in its group: the live builder lists today's closed legs (Kite net qty 0 with a
realised pnl), the page stores them per group (PUT /api/v1/portfolio/man-closed-legs), and every
group / tile / history total adds their realised P&L. Save Snapshot (POST /man-snapshot) is gone.
"""
from __future__ import annotations

import importlib.util
from datetime import date, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from rita.models.man_closed_leg import ManClosedLegModel
from rita.schemas.man_closed_leg import ManClosedLegsRecordRequest
from rita.services.man_closed_leg_service import ManClosedLegService
from rita.services.fno_position_label import position_full_label
from tests.unit.test_f46_p2_manoeuvre_live import _build, _net_row, _positions, BOOK

URL = "/api/v1/portfolio/man-closed-legs"
VERSIONS = Path(__file__).resolve().parents[2] / "alembic" / "versions"


# ── Builder: closed legs listed ────────────────────────────────────────────────

def test_builder_lists_legs_closed_today_with_their_realised_pnl():
    rows = [_net_row(ts, q, avg, ltp, pnl) for ts, _, _, q, avg, ltp, pnl in BOOK]
    rows.append(_net_row("BANKNIFTY27JAN62000CE", 0, 0.0, 2000.0, 1500.0))
    view = _build(positions=_positions(rows))
    (c,) = view.closed_legs
    assert c.instrument == "BANKNIFTY27JAN62000CE" and c.type == "CE" and c.strike == 62000.0
    assert c.pnl == 1500.0
    assert c.full == position_full_label("BANKNIFTY", "CE", 62000.0, "JAN")   # matches the lotKeys
    assert view.totals.booked_today == 1500.0 and view.totals.open_legs == 6
    assert all(leg.instrument != c.instrument for leg in view.legs)


def test_builder_closed_leg_without_kite_pnl_is_listed_with_null():
    rows = [_net_row("BANKNIFTY27JAN62000CE", 0, 0.0, 2000.0, None)]
    (c,) = _build(positions=_positions(rows)).closed_legs
    assert c.pnl is None


def test_builder_without_closed_legs_returns_empty_list():
    assert _build().closed_legs == []


# ── Routes ─────────────────────────────────────────────────────────────────────

def _legs(*items):
    return [{"instrument": i, "full": f, "group_id": g, "lot_count": n, "realised_pnl": p}
            for i, f, g, n, p in items]


def test_get_empty(client):
    r = client.get(URL + "?month=JAN&und=NIFTY")
    assert r.status_code == 200 and r.json() == {"legs": []}


def test_put_then_get(client):
    body = {"month": "JAN", "und": "NIFTY",
            "legs": _legs(("NIFTY27JAN25700CE", "NIFTY 25700 CE JAN", "spread", 1, 5000.0),
                          ("NIFTY27JAN26000CE", "NIFTY 26000 CE JAN", None, 1, -200.0))}
    assert client.put(URL, json=body).status_code == 200
    legs = client.get(URL + "?month=jan&und=nifty").json()["legs"]
    assert {(c["instrument"], c["group_id"], c["realised_pnl"]) for c in legs} == {
        ("NIFTY27JAN25700CE", "spread", 5000.0), ("NIFTY27JAN26000CE", None, -200.0)}
    assert all(c["closed_on"] == date.today().isoformat() and c["source"] == "kite_positions" for c in legs)


def test_same_day_put_replaces_and_other_days_stay(client, db_session):
    ManClosedLegService(db_session).record(ManClosedLegsRecordRequest(
        month="JAN", und="NIFTY",
        legs=_legs(("NIFTY27JAN25000CE", "NIFTY 25000 CE JAN", "spread", 1, 1000.0))),
        day=date.today() - timedelta(days=3))
    client.put(URL, json={"month": "JAN", "und": "NIFTY",
                          "legs": _legs(("NIFTY27JAN25700CE", "NIFTY 25700 CE JAN", "spread", 1, 10.0))})
    client.put(URL, json={"month": "JAN", "und": "NIFTY",
                          "legs": _legs(("NIFTY27JAN25700CE", "NIFTY 25700 CE JAN", "spread", 1, 20.0))})
    legs = client.get(URL + "?month=JAN&und=NIFTY").json()["legs"]
    assert [c["realised_pnl"] for c in legs] == [1000.0, 20.0]          # ordered by close date
    assert db_session.query(ManClosedLegModel).count() == 2


def test_empty_put_clears_only_today(client, db_session):
    ManClosedLegService(db_session).record(ManClosedLegsRecordRequest(
        month="JAN", und="NIFTY", legs=_legs(("A", "A", "spread", 1, 1.0))),
        day=date.today() - timedelta(days=1))
    client.put(URL, json={"month": "JAN", "und": "NIFTY", "legs": _legs(("B", "B", "spread", 1, 2.0))})
    client.put(URL, json={"month": "JAN", "und": "NIFTY", "legs": []})   # leg re-opened today
    assert [c["instrument"] for c in client.get(URL + "?month=JAN&und=NIFTY").json()["legs"]] == ["A"]


def test_tiles_are_isolated(client):
    client.put(URL, json={"month": "JAN", "und": "NIFTY", "legs": _legs(("A", "A", "spread", 1, 1.0))})
    assert client.get(URL + "?month=JAN&und=BANKNIFTY").json() == {"legs": []}
    assert client.get(URL + "?month=FEB&und=NIFTY").json() == {"legs": []}


@pytest.mark.parametrize("body", [
    {"und": "NIFTY", "legs": []},
    {"month": "JAN", "und": "NIFTY", "legs": [{"instrument": "A", "full": "A"}]},           # no pnl
    {"month": "JAN", "und": "NIFTY", "legs": [{"instrument": "A", "full": "A", "realised_pnl": None}]},
    {"month": "JAN", "und": "NIFTY", "legs": [{"instrument": "A", "full": "A", "realised_pnl": 1,
                                                "lot_count": 0}]},
])
def test_put_validation(client, body):
    assert client.put(URL, json=body).status_code == 422


def test_get_needs_month_and_und(client):
    assert client.get(URL).status_code == 422


def test_save_snapshot_route_is_gone(client):
    assert client.post("/api/v1/portfolio/man-snapshot", json={}).status_code in (404, 405)


# ── Migration ──────────────────────────────────────────────────────────────────

def test_migration_matches_model_and_is_idempotent():
    spec = importlib.util.spec_from_file_location("m", VERSIONS / "20261128_add_man_closed_legs.py")
    mig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig)
    assert mig.down_revision == "20261128_add_man_pnl_history"
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        mig.op = Operations(MigrationContext.configure(conn))
        mig.upgrade()
        mig.upgrade()
        cols = [c["name"] for c in sa.inspect(conn).get_columns("man_closed_legs")]
        assert cols == [c.name for c in ManClosedLegModel.__table__.columns]
        mig.downgrade()
        assert "man_closed_legs" not in sa.inspect(conn).get_table_names()
        mig.downgrade()
