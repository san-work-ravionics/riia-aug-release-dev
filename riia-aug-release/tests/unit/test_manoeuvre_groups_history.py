"""Unit tests — Manoeuvre group assignments and daily P&L history (2026-11-28).

PUT/GET /api/v1/portfolio/man-groups      → man_group_assignments (one row per und + month)
PUT/GET /api/v1/portfolio/man-pnl-history → man_pnl_history (per day × und × month × group + total)

Uses the conftest ``client`` / ``db_session`` fixtures (in-memory SQLite). The two Alembic
migrations are run against an in-memory engine through ``alembic.operations.Operations``.
"""
from __future__ import annotations

import importlib.util
from datetime import date, timedelta
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from rita.models.man_group_assignment import ManGroupAssignmentModel
from rita.models.man_pnl_history import ManPnlHistoryModel
from rita.schemas.man_pnl_history import ManPnlRecordRequest
from rita.services.man_pnl_history_service import ManPnlHistoryService

GROUPS = "/api/v1/portfolio/man-groups"
HIST = "/api/v1/portfolio/man-pnl-history"
VERSIONS = Path(__file__).resolve().parents[2] / "alembic" / "versions"


# ── man-groups ─────────────────────────────────────────────────────────────────

SETUP = {
    "month": "JAN", "und": "BANKNIFTY",
    "groupState": {"anchor": {"name": "My Anchor", "view": "bear"}},
    "assign": {"BANKNIFTY 60000 CE JAN_L1": "hedge", "BANKNIFTY FUT JAN_L1": "futures"},
}


def test_groups_get_before_save_is_404(client):
    assert client.get(GROUPS + "?month=JAN&und=BANKNIFTY").status_code == 404


def test_groups_put_then_get_returns_the_page_contract(client):
    r = client.put(GROUPS, json=SETUP)
    assert r.status_code == 200
    assert r.json() == {"groupState": SETUP["groupState"], "assign": SETUP["assign"]}
    r = client.get(GROUPS + "?month=JAN&und=BANKNIFTY")
    assert r.status_code == 200
    assert r.json() == {"groupState": SETUP["groupState"], "assign": SETUP["assign"]}


def test_groups_put_replaces_one_row_per_tile(client, db_session):
    client.put(GROUPS, json=SETUP)
    client.put(GROUPS, json={**SETUP, "assign": {"X_L1": "spread"}})
    assert client.get(GROUPS + "?month=JAN&und=BANKNIFTY").json()["assign"] == {"X_L1": "spread"}
    assert db_session.query(ManGroupAssignmentModel).count() == 1


def test_groups_month_and_underlying_are_case_insensitive_and_isolated(client):
    client.put(GROUPS, json={**SETUP, "month": "jan", "und": "banknifty"})
    assert client.get(GROUPS + "?month=JAN&und=BANKNIFTY").status_code == 200
    assert client.get(GROUPS + "?month=JAN&und=NIFTY").status_code == 404
    assert client.get(GROUPS + "?month=FEB&und=BANKNIFTY").status_code == 404


def test_groups_without_params_keeps_the_summary_list(client):
    r = client.get(GROUPS)
    assert r.status_code == 200 and r.json() == []


@pytest.mark.parametrize("body", [{"und": "NIFTY"}, {"month": "JAN"}, {"month": "", "und": "NIFTY"},
                                  {"month": "JANUARY12", "und": "NIFTY"}])
def test_groups_put_validation(client, body):
    assert client.put(GROUPS, json=body).status_code == 422


# ── man-pnl-history ────────────────────────────────────────────────────────────

def _body(now, exp, gnow, notes=None, month="JAN", und="BANKNIFTY"):
    return {
        "month": month, "und": und, "notes": notes,
        "groups": [
            {"id": "anchor", "name": "Monthly Anchor", "pnl_now": gnow, "pnl_at_expiry": exp,
             "sl_pnl": -500, "target_pnl": 900, "lot_count": 2},
            {"id": "hedge", "name": "Hedge", "pnl_now": 0, "lot_count": 0},
        ],
        "total": {"id": "total", "pnl_now": now, "pnl_at_expiry": exp, "lot_count": 6},
    }


def test_history_empty(client):
    r = client.get(HIST + "?month=JAN&und=BANKNIFTY")
    assert r.status_code == 200 and r.json() == {"days": [], "portfolio": []}


def test_history_days_in_date_order_with_groups_and_total(client, db_session):
    svc = ManPnlHistoryService(db_session)
    today = date.today()
    svc.record(ManPnlRecordRequest(**_body(100, 50, 10)), day=today - timedelta(days=2))
    svc.record(ManPnlRecordRequest(**_body(200, 60, 20)), day=today - timedelta(days=1))
    assert client.put(HIST, json=_body(72027, 6147, 30, notes="after roll")).status_code == 200

    days = client.get(HIST + "?month=jan&und=banknifty").json()["days"]
    assert [d["date"] for d in days] == [(today - timedelta(days=n)).isoformat() for n in (2, 1, 0)]
    assert [d["total"]["pnl_now"] for d in days] == [100, 200, 72027]
    last = days[-1]
    assert last["total"]["pnl_at_expiry"] == 6147 and last["total"]["id"] == "total"
    anchor = next(g for g in last["groups"] if g["id"] == "anchor")
    assert anchor == {"id": "anchor", "name": "Monthly Anchor", "pnl_now": 30, "pnl_at_expiry": 6147,
                      "sl_pnl": -500, "target_pnl": 900, "lot_count": 2}
    assert all(g["id"] != "total" for d in days for g in d["groups"])
    total_row = db_session.query(ManPnlHistoryModel).filter_by(date=today, group_id="total").one()
    assert total_row.notes == "after roll"


def test_history_same_day_put_replaces(client, db_session):
    client.put(HIST, json=_body(1, 1, 1))
    client.put(HIST, json=_body(2, 2, 2))
    days = client.get(HIST + "?month=JAN&und=BANKNIFTY").json()["days"]
    assert len(days) == 1 and days[0]["total"]["pnl_now"] == 2
    assert db_session.query(ManPnlHistoryModel).count() == 3   # 2 groups + total, not doubled


def test_history_tiles_are_isolated(client):
    client.put(HIST, json=_body(1, 1, 1))
    client.put(HIST, json=_body(9, 9, 9, und="NIFTY"))
    assert client.get(HIST + "?month=JAN&und=BANKNIFTY").json()["days"][0]["total"]["pnl_now"] == 1
    assert client.get(HIST + "?month=FEB&und=BANKNIFTY").json()["days"] == []


def test_history_portfolio_line_sums_every_tile_per_day(client, db_session):
    svc = ManPnlHistoryService(db_session)
    today = date.today()
    yday = today - timedelta(days=1)
    svc.record(ManPnlRecordRequest(**_body(100, 0, 0)), day=yday)                        # BANKNIFTY JAN
    svc.record(ManPnlRecordRequest(**_body(-40, 0, 0, und="NIFTY")), day=yday)           # NIFTY JAN
    svc.record(ManPnlRecordRequest(**_body(25, 0, 0, und="NIFTY", month="FEB")), day=yday)
    svc.record(ManPnlRecordRequest(**_body(300, 0, 0, und="NIFTY")), day=today)          # only one tile today

    # The portfolio line is the same whichever tile the page asks for, incl. a tile with no days.
    for q in ("?month=JAN&und=BANKNIFTY", "?month=DEC&und=NIFTY"):
        pf = client.get(HIST + q).json()["portfolio"]
        assert pf == [
            {"date": yday.isoformat(), "pnl_now": 85.0, "tiles": 3},
            {"date": today.isoformat(), "pnl_now": 300.0, "tiles": 1},
        ]
    # Group rows never count, only each tile's total.
    assert client.get(HIST + "?month=JAN&und=BANKNIFTY").json()["days"][0]["total"]["pnl_now"] == 100


def test_history_without_params_keeps_the_portfolio_list(client):
    r = client.get(HIST)
    assert r.status_code == 200 and isinstance(r.json(), list)


def test_history_null_at_expiry_is_kept_null(client):
    body = _body(5, None, 5)
    client.put(HIST, json=body)
    day = client.get(HIST + "?month=JAN&und=BANKNIFTY").json()["days"][0]
    assert day["total"]["pnl_at_expiry"] is None


@pytest.mark.parametrize("body", [
    {"month": "JAN", "und": "NIFTY", "groups": []},                                   # no total
    {"month": "JAN", "und": "NIFTY", "total": {"id": "total"}},                       # no pnl_now
    {"month": "", "und": "NIFTY", "total": {"id": "total", "pnl_now": 1}},
    {"month": "JAN", "und": "NIFTY", "total": {"id": "total", "pnl_now": None}},      # C2: unknown total
])
def test_history_put_validation(client, body):
    assert client.put(HIST, json=body).status_code == 422


def test_history_does_not_change_overview_summary(client):
    """History has its own table on purpose: /portfolio/summary sums every `portfolio` row."""
    before = client.get("/api/v1/portfolio/summary").json()
    client.put(HIST, json=_body(999999, 1, 999999))
    after = client.get("/api/v1/portfolio/summary").json()
    assert after["total_pnl"] == before["total_pnl"]
    assert after["lot_count"] == before["lot_count"]


# ── Migrations ─────────────────────────────────────────────────────────────────

def _load(name):
    spec = importlib.util.spec_from_file_location(name, VERSIONS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("name,table,model,down", [
    ("20261128_add_man_group_assignments", "man_group_assignments", ManGroupAssignmentModel,
     "20261115_add_algo_registry"),
    ("20261128_add_man_pnl_history", "man_pnl_history", ManPnlHistoryModel,
     "20261128_add_man_group_assignments"),
])
def test_migration_matches_model_and_is_idempotent(name, table, model, down):
    mig = _load(name)
    assert mig.revision == name and mig.down_revision == down
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        mig.op = Operations(MigrationContext.configure(conn))
        mig.upgrade()
        mig.upgrade()          # inspector guard: create_all may have made the table already
        insp = sa.inspect(conn)
        cols = [c["name"] for c in insp.get_columns(table)]
        assert cols == [c.name for c in model.__table__.columns]
        uniques = {tuple(u["column_names"]) for u in insp.get_unique_constraints(table)}
        model_uniques = {tuple(c.name for c in uc.columns) for uc in model.__table__.constraints
                         if isinstance(uc, sa.UniqueConstraint)}
        assert uniques == model_uniques
        mig.downgrade()
        assert table not in sa.inspect(conn).get_table_names()
        mig.downgrade()        # no-op when already gone


def test_migration_chain_has_one_head_and_includes_both():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    script = ScriptDirectory.from_config(Config(str(VERSIONS.parents[1] / "alembic.ini")))
    heads = script.get_heads()
    assert len(heads) == 1, heads
    chain = {rev.revision for rev in script.walk_revisions()}
    assert {"20261128_add_man_group_assignments", "20261128_add_man_pnl_history"} <= chain
