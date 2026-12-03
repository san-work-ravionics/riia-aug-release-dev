"""Unit tests — F47 Phase 1: ``manoeuvres.und`` + the page-action mirror + the migration.

POST /api/v1/portfolio/adjust-position-action derives the underlying on the server (no JS change),
a legacy body (no ``und``) still works, and assign / unassign / remove are mirrored into
``man_events``. The migration creates man_events + manoeuvres.und, matches the ORM models and is
idempotent / reversible.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from rita.models.man_event import ManEventModel
from rita.models.manoeuvres import ManoeuvreModel

URL = "/api/v1/portfolio/adjust-position-action"
VERSIONS = Path(__file__).resolve().parents[2] / "alembic" / "versions"


def _post(client, **kw):
    body = {"date": "", "month": "JAN", "action": "assign", "lot_key": "NIFTY 26000 CE JAN_L1",
            "from_group": "", "to_group": "spread", "nifty_spot": 25900.0, "banknifty_spot": None}
    body.update(kw)
    return client.post(URL, json=body)


@pytest.mark.parametrize("lot_key, extra, und", [
    ("NIFTY 26000 CE JAN_L1", {}, "NIFTY"),
    ("BANKNIFTY FUT JAN_L2", {}, "BANKNIFTY"),
    ("NIFTY26MAY22700CE_L1", {}, "NIFTY"),
    ("X_L1", {"und": "BANKNIFTY"}, "BANKNIFTY"),
    ("X_L1", {}, None),
])
def test_und_is_derived_and_stored(client, db_session, lot_key, extra, und):
    r = _post(client, lot_key=lot_key, **extra)
    assert r.status_code == 200 and r.json()["status"] == "ok"
    (row,) = db_session.query(ManoeuvreModel).all()
    assert row.und == und


def test_legacy_body_without_und_is_unchanged(client):
    r = client.post(URL, json={"date": "2026-05-17", "month": "MAY", "action": "add",
                               "lot_key": "NIFTY26MAY22700CE_L1"})
    assert r.status_code == 200
    assert set(r.json()) == {"status", "manoeuvre_id"} and r.json()["status"] == "ok"


@pytest.mark.parametrize("action, group_field, group", [
    ("assign", "to_group", "spread"), ("unassign", "from_group", "spread"),
    ("remove", "from_group", "hedge"),
])
def test_page_action_is_mirrored(client, db_session, action, group_field, group):
    groups = {"from_group": "", "to_group": "", group_field: group}
    r = _post(client, action=action, **groups)
    mid = r.json()["manoeuvre_id"]
    (ev,) = db_session.query(ManEventModel).all()
    assert ev.fill_key == f"page|{mid}" and ev.source == "page" and ev.event_type == action
    assert ev.group_id == group and ev.group_basis == "page"
    assert ev.underlying == "NIFTY" and ev.expiry_month == "JAN"
    assert ev.full == "NIFTY 26000 CE JAN" and ev.lot_key == "NIFTY 26000 CE JAN_L1"
    assert ev.spot == 25900.0 and ev.spot_basis == "page"


@pytest.mark.parametrize("kw", [{"action": "add"}, {"action": "roll"}, {"lot_key": "X_L1"},
                                {"month": ""}])
def test_other_actions_or_unknown_tile_are_not_mirrored(client, db_session, kw):
    assert _post(client, **kw).json()["status"] == "ok"
    assert db_session.query(ManEventModel).count() == 0


def test_mirror_failure_never_changes_the_response(client, db_session, monkeypatch):
    from rita.services.man_event_service import ManEventService

    def boom(self, *a, **k):
        raise RuntimeError("mirror down")
    monkeypatch.setattr(ManEventService, "record_page_action", boom)
    r = _post(client)
    assert r.status_code == 200 and r.json()["status"] == "ok"
    assert db_session.query(ManoeuvreModel).count() == 1


# ── Migration ─────────────────────────────────────────────────────────────────

def _load_migration():
    spec = importlib.util.spec_from_file_location("m47", VERSIONS / "20261128_add_man_events.py")
    mig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig)
    return mig


def test_migration_matches_models_and_is_idempotent():
    mig = _load_migration()
    assert mig.revision == "20261128_add_man_events"
    assert mig.down_revision == "20261128_add_man_closed_legs"
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        legacy_cols = [c for c in ManoeuvreModel.__table__.columns if c.name != "und"]
        sa.Table("manoeuvres", sa.MetaData(),
                 *[sa.Column(c.name, c.type, primary_key=c.primary_key) for c in legacy_cols]
                 ).create(conn)
        conn.execute(sa.text("INSERT INTO manoeuvres (manoeuvre_id, timestamp, date, month, action, "
                             "lot_key, recorded_at) VALUES ('m1', '2026-05-17 10:00:00', "
                             "'2026-05-17', 'MAY', 'add', 'X_L1', '2026-05-17 10:00:00')"))
        mig.op = Operations(MigrationContext.configure(conn))
        mig.upgrade()
        mig.upgrade()
        insp = sa.inspect(conn)
        cols = [c["name"] for c in insp.get_columns("man_events")]
        assert cols == [c.name for c in ManEventModel.__table__.columns]
        idx = {i["name"] for i in insp.get_indexes("man_events")}
        assert idx == {i.name for i in ManEventModel.__table__.indexes}
        man_cols = [c["name"] for c in insp.get_columns("manoeuvres")]
        assert "und" in man_cols
        assert conn.execute(sa.text("SELECT und FROM manoeuvres")).scalar() is None   # no back-fill
        mig.downgrade()
        insp = sa.inspect(conn)
        assert "man_events" not in insp.get_table_names()
        assert "und" not in [c["name"] for c in insp.get_columns("manoeuvres")]
        assert conn.execute(sa.text("SELECT count(*) FROM manoeuvres")).scalar() == 1
        mig.downgrade()
