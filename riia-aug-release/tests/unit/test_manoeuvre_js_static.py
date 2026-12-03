"""Static checks — Manoeuvre page JS/HTML/locales (F46 Phase 2 + 2026-11-28 changes).

No browser. Reads the files as text; the ``node --check`` parse runs only where node exists
(GitHub ubuntu runners ship it; skipped otherwise).
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DASH = ROOT / "dashboard"
JS = DASH / "js"
MAN = JS / "fno" / "manoeuvre.js"
LIVE = JS / "fno" / "manoeuvre-live.js"
KITE = JS / "fno" / "kite-session.js"
FNO_HTML = DASH / "fno.html"
LOCALES = {lang: JS / "locales" / f"{lang}.js" for lang in ("en", "fr", "nl")}

_KEY = re.compile(r"""^\s*['"]([A-Za-z0-9_.]+)['"]\s*:""", re.M)


def _read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def _keys(lang: str) -> set[str]:
    return set(_KEY.findall(_read(LOCALES[lang])))


# ── Parse ──────────────────────────────────────────────────────────────────────

@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
@pytest.mark.parametrize("path", [MAN, LIVE, KITE, *LOCALES.values()], ids=lambda p: p.name)
def test_js_parses_as_es_module(path, tmp_path):
    copy = tmp_path / (path.stem + ".mjs")
    copy.write_text(_read(path), encoding="utf-8")
    r = subprocess.run(["node", "--check", str(copy)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr


# ── Locales ────────────────────────────────────────────────────────────────────

def test_locale_parity_en_fr_nl():
    en, fr, nl = _keys("en"), _keys("fr"), _keys("nl")
    assert en == fr, (sorted(en - fr), sorted(fr - en))
    assert en == nl, (sorted(en - nl), sorted(nl - en))


def test_every_manoeuvre_key_used_exists_in_all_locales():
    used = set()
    for p in (MAN, LIVE, KITE):
        # complete literal keys only — t('man.kite_return_' + code) is built at runtime
        used |= set(re.findall(r"""\bt\(\s*['"](man\.[a-z0-9_]+)['"]\s*\)""", _read(p)))
    used |= set(re.findall(r"""['"](man\.[a-z0-9_]+)['"]""",
                           _read(MAN).split("_LIVE_LOGIN_REASONS", 1)[1].split("};", 1)[0]))
    used |= set(re.findall(r'data-i18n="(man\.[a-z0-9_]+)"', _read(FNO_HTML)))
    assert used, "no man.* keys found — the regex no longer matches the code"
    for lang in LOCALES:
        missing = sorted(used - _keys(lang))
        assert not missing, f"{lang}: {missing}"


@pytest.mark.parametrize("key", ["man.history_hint", "man.total_lbl", "man.pool_lbl",
                                 "man.exp_needs_refresh", "man.history_missing_pnl"])
def test_new_keys_present(key):
    for lang in LOCALES:
        assert key in _keys(lang), lang


@pytest.mark.parametrize("key", ["man.live_hint", "man.live_groups_title", "man.live_hidden_assign",
                                 "man.save_snapshot_hint", "man.at_target"])
def test_pruned_keys_gone(key):
    for lang in LOCALES:
        assert key not in _keys(lang), lang


# ── Code Review C2: a missing Kite P&L is never counted as 0 ───────────────────

def test_live_rows_keep_null_pnl():
    src = _read(LIVE)
    assert "pnl: _isNum(l.pnl) ? l.pnl : null" in src
    assert "? l.pnl : 0" not in src


def test_manoeuvre_sums_now_pnl_through_the_null_aware_helper():
    src = _read(MAN)
    assert "function manNowSum(values)" in src
    assert not re.search(r"s \+ lot\.lotPnl, 0\)", src), "a raw reduce over lotPnl treats null as 0"
    assert not re.search(r"s \+ p\.pnl, 0\)", src)
    assert "p.pnl == null ? null : p.pnl / nLots" in src


# ── API contract (page ↔ routes) ───────────────────────────────────────────────

def test_page_uses_the_group_and_history_routes():
    src = _read(MAN)
    assert "/api/v1/portfolio/man-groups?month=${month}&und=${und}" in src
    assert re.search(r"man-groups',\s*\{\s*method:\s*'PUT'", src)
    assert re.search(r"man-pnl-history',\s*\{\s*method:\s*'PUT'", src)
    assert "/api/v1/portfolio/man-pnl-history?month=${month}&und=${manSelectedUnd}" in src
    assert "data.days" in src and "d.groupState" in src and "d.assign" in src


def test_history_point_fields_match_the_schema():
    from rita.schemas.man_pnl_history import ManPnlPoint

    src = _read(MAN)
    block = src.split("function manTileTotals", 1)[1].split("\n}\n", 1)[0]
    for field in ManPnlPoint.model_fields:
        assert f"{field}:" in block, field


# ── Layout: history chart between the month tiles and the Groups card ──────────

def test_history_container_sits_between_tiles_and_groups():
    html = _read(FNO_HTML)
    tiles = html.index('id="man-month-tiles"')
    hist = html.index('id="man-hist-container"')
    groups = html.index("<!-- Section 2: Groups -->")
    assert tiles < hist < groups


def test_removed_live_strip_and_table_are_not_referenced():
    html, src = _read(FNO_HTML), _read(MAN)
    # the .man-spark-* CSS classes are reused by the new panels; the old per-group canvas ids are gone
    for gone in ("man-live-strip", "man-live-groups", "man-spark-${", "man-spark-empty-",
                 "man-hist-group", "man-hist-total"):
        assert gone not in html and gone not in src, gone
