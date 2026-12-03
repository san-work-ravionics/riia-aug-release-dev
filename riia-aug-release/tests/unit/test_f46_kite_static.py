"""Static checks — F46: FnO wiring, DOM IDs, locale keys, F46 P4 migration checks, ignore rules.

Reads source files as text only; git checks are skipped when git is unavailable.
The real secret files are never opened — ``git check-ignore --no-index`` checks names only.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DASH = ROOT / "dashboard"

KITE_KEYS = (
    "man.kite_label", "man.kite_logged_in", "man.kite_not_logged_in", "man.kite_expired",
    "man.kite_not_configured", "man.kite_unknown", "man.kite_login_btn", "man.kite_return_ok",
    "man.kite_return_cancelled", "man.kite_return_invalid_state", "man.kite_return_not_configured",
    "man.kite_return_failed", "man.kite_redirect_mismatch",
)

NEW_FILES = (
    "src/rita/services/kite_credentials.py",
    "src/rita/services/kite_client.py",
    "src/rita/services/kite_session_service.py",
    "src/rita/repositories/kite_session_file.py",
    "src/rita/schemas/kite_session.py",
    "src/rita/api/v1/workflow/kite_session.py",
    "src/rita/api/experience/fno_kite_status.py",
    "dashboard/js/fno/kite-session.js",
    "tests/unit/test_f46_kite_client.py",
    "tests/unit/test_f46_kite_session_routes.py",
    "tests/unit/test_f46_kite_static.py",
)


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


# ── JS wiring ──────────────────────────────────────────────────────────────────

def test_main_js_wires_kite_session_module():
    src = _read("dashboard/js/fno/main.js")
    assert re.search(r"import\s*\{[^}]*\bloadKiteStatus\b[^}]*\}\s*from\s*'\./kite-session\.js'", src)
    loader = re.search(r"_sectionLoaders\['manoeuvre'\]\s*=\s*\(\)\s*=>\s*\{([^}]*)\}\s*;", src)
    assert loader, "Manoeuvre loader must be an arrow function"
    assert "loadKiteStatus()" in loader.group(1) and "manRefreshLive()" in loader.group(1)
    assert re.search(r"window\.kiteLogin\s*=\s*kiteLogin\s*;", src)
    assert re.search(r"window\.loadKiteStatus\s*=\s*loadKiteStatus\s*;", src)
    assert "kiteHandleLoginReturn()" in src


def test_kite_session_js_exports_and_relative_paths():
    src = _read("dashboard/js/fno/kite-session.js")
    for name in ("loadKiteStatus", "kiteLogin", "kiteHandleLoginReturn"):
        assert re.search(rf"export\s+(async\s+)?function\s+{name}\b", src), name
    assert "'/api/v1/experience/fno/kite-status'" in src
    assert "'/api/v1/kite/login'" in src
    assert "http://" not in src and "https://" not in src
    assert "innerHTML" not in src


# ── DOM IDs ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("dom_id", [
    "man-kite-chip", "man-kite-chip-dot", "man-kite-chip-text", "man-kite-login-btn", "man-kite-chip-note",
])
def test_fno_html_has_chip_ids(dom_id):
    html = _read("dashboard/fno.html")
    assert f'id="{dom_id}"' in html


def test_fno_html_login_button_calls_kite_login():
    html = _read("dashboard/fno.html")
    assert re.search(r'id="man-kite-login-btn"[^>]*onclick="kiteLogin\(\)"', html)


# ── Locales ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("lang", ["en", "fr", "nl"])
def test_locale_has_all_13_kite_keys(lang):
    src = _read(f"dashboard/js/locales/{lang}.js")
    found = set(re.findall(r"['\"](man\.kite_[a-z_]+)['\"]\s*:", src))
    assert found == set(KITE_KEYS), f"{lang}: missing={set(KITE_KEYS) - found} extra={found - set(KITE_KEYS)}"


# ── Git checks ─────────────────────────────────────────────────────────────────

def _git(*args: str) -> subprocess.CompletedProcess:
    if shutil.which("git") is None:
        pytest.skip("git not available")
    try:
        return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, encoding="utf-8", timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        pytest.skip(f"git not runnable: {exc}")


def test_kite_middleware_client_removed_from_tree():
    """F46 P4: kite_middleware_client.py must have been git-removed (not present in working tree)."""
    path = ROOT / "src" / "rita" / "services" / "kite_middleware_client.py"
    assert not path.exists(), "kite_middleware_client.py still present — run git rm"


def test_callers_import_kite_market_data():
    """F46 P4: all former kite_middleware_client callers must import kite_market_data."""
    callers = [
        "src/rita/api/experience/fno_kite_live.py",
        "src/rita/api/experience/rita.py",
        "src/rita/api/experience/portfolio_hedge.py",
        "src/rita/api/experience/fno_trade_analysis.py",
        "src/rita/api/experience/fno_trade_analytics.py",
        "src/rita/services/fno_trade_analysis_service.py",
    ]
    for rel in callers:
        src = _read(rel)
        assert "kite_middleware_client" not in src, f"{rel} still imports kite_middleware_client"
        assert "kite_market_data" in src, f"{rel} does not import kite_market_data"


@pytest.mark.parametrize("name", ["zerodha-api-key.env", "zerodha-access-token.json", "zerodha-access-token.json.tmp"])
def test_secret_files_are_git_ignored(name):
    res = _git("check-ignore", "--no-index", "-q", name)
    assert res.returncode == 0, f"{name} is not git-ignored"


def test_new_source_and_test_files_not_git_ignored():
    res = _git("check-ignore", "--no-index", *NEW_FILES)
    assert res.returncode == 1, f"ignored by .gitignore: {res.stdout.strip()}"
    assert res.stdout.strip() == ""


def test_dockerignore_excludes_secret_files():
    src = _read(".dockerignore")
    lines = {ln.strip() for ln in src.splitlines()}
    assert "*.env" in lines
    assert "zerodha-*" in lines
