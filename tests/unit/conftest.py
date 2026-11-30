"""Unit-test fixtures for RITA — DB session and TestClient.

Notes
-----
- No autouse fixtures. Existing API tests (test_api_system.py, etc.) create
  their own TestClient and manage DI overrides independently; this conftest
  must not interfere with them.
- The ``db_session`` fixture creates an isolated in-memory SQLite database for
  each test function and drops all tables on teardown.
- The ``client`` fixture wires ``db_session`` into FastAPI's ``get_db``
  dependency so repository tests can hit the full request stack if needed.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

# ---------------------------------------------------------------------------
# Config-path patch — must happen before any rita import so that
# get_settings() resolves the real config/ directory.
# ---------------------------------------------------------------------------
import rita.config as _rita_config  # noqa: E402

_rita_config._CONFIG_DIR = Path(__file__).parent.parent.parent / "config"
_rita_config.get_settings.cache_clear()

# ---------------------------------------------------------------------------
# Patch pandas.read_csv for agent_panel — worktree has no data CSV files.
# The patch must wrap the import of rita.main to prevent module-level
# _load_april_data() from failing on first import.
# ---------------------------------------------------------------------------
from unittest.mock import patch as _patch  # noqa: E402
import pandas as _pd  # noqa: E402

_empty_df = _pd.DataFrame({
    "date": _pd.Series([], dtype="datetime64[ns]"),
    "close": _pd.Series([], dtype=float),
    "open": _pd.Series([], dtype=float),
    "high": _pd.Series([], dtype=float),
    "low": _pd.Series([], dtype=float),
    "volume": _pd.Series([], dtype=float),
})
with _patch("pandas.read_csv", return_value=_empty_df):
    from rita.database import Base, get_db  # noqa: E402
    import rita.models  # noqa: F401, E402 — registers all ORM models with Base.metadata
    from fastapi.testclient import TestClient  # noqa: E402
    from rita.main import app  # noqa: E402


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(scope="function")
def db_session():
    """In-memory SQLite session.

    Creates all ORM tables before each test and drops them on teardown so
    every test starts with a clean, empty schema.
    """
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(engine)
        engine.dispose()


@pytest.fixture(scope="function")
def client(db_session):
    """TestClient whose ``get_db`` dependency returns the in-memory session.

    Cleans up the override after the test so it does not bleed into other
    tests that create their own TestClient.
    """
    def override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.pop(get_db, None)


@pytest.fixture(scope="session", autouse=True)
def _mcp_call_log_to_temp_db(tmp_path_factory):
    """F44 P1 review — the MCP call logger never writes into the real dev rita.db during tests.

    The one exception to "no autouse fixtures" above: it only redirects
    ``rita.core.mcp_logger`` (tool calls made by any test are logged to a throwaway SQLite DB)
    and touches no DI override, so it cannot interfere with other tests.
    """
    from rita.core import mcp_logger

    engine = create_engine(
        f"sqlite:///{tmp_path_factory.mktemp('mcp_log') / 'mcp_calls.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    mcp_logger.set_session_factory(sessionmaker(bind=engine))
    try:
        yield
    finally:
        mcp_logger.set_session_factory(None)
        engine.dispose()


@pytest.fixture(scope="session", autouse=True)
def _man_event_capture_isolated(tmp_path_factory):
    """F47 P1 — the Kite event capture that PUT /man-closed-legs schedules never reaches the real
    Kite API or the real dev rita.db during tests.

    Same kind of exception to "no autouse fixtures" as the MCP logger one above: it only redirects
    ``rita.services.man_event_capture`` (its own session factory -> a throwaway SQLite DB; its Kite
    client -> an unconfigured one, so every call returns ``not_configured`` with no network) and
    touches no DI override.
    """
    from rita.repositories.kite_session_file import KiteSessionFileRepo
    from rita.services import man_event_capture
    from rita.services.kite_client import KiteClient

    tmp = tmp_path_factory.mktemp("man_events")
    engine = create_engine(f"sqlite:///{tmp / 'man_events.db'}",
                           connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    man_event_capture.set_session_factory(sessionmaker(bind=engine))
    man_event_capture.set_client_factory(
        lambda: KiteClient(lambda: None, KiteSessionFileRepo(tmp / "no_session.json")))
    man_event_capture.reset_bundle_cache()
    try:
        yield
    finally:
        man_event_capture.set_session_factory(None)
        man_event_capture.set_client_factory(None)
        man_event_capture.reset_bundle_cache()
        engine.dispose()


@pytest.fixture(scope="function")
def api_user():
    """Generic authenticated user mock for endpoint tests.

    Returns a MagicMock user with a stable ``id``.  Tests that need this
    fixture manage their own ``get_current_user`` override and clean it up
    in a try/finally block; this fixture only provides the user object.
    """
    from unittest.mock import MagicMock

    u = MagicMock()
    u.id = "u-test"
    return u
