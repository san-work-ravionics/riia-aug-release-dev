"""Unit tests — F46 Phase 2 follow-ups on the read-only Kite client.

R7  a rejected login exchange (POST /session/token) is ``kite_error``, never ``token_expired``,
    never flags or stores a session, and logs Kite's redacted message.
C3  a 429 on the login exchange keeps the specific rate-limit message.
R8  single-flight NFO instruments download: concurrent first-of-day calls download once.

FAKE credentials only; every client uses ``httpx.MockTransport``.
"""
from __future__ import annotations

import threading
import time

import httpx
import pytest

from rita.services import kite_client as kc
from tests.unit.test_f46_kite_client import (
    FAKE_REQ,
    FAKE_SECRET,
    Recorder,
    _assert_no_secrets,
    _make_client,
)

_CSV = (
    "instrument_token,exchange_token,tradingsymbol,name,last_price,expiry,strike,tick_size,lot_size,"
    "instrument_type,segment,exchange\n"
    "12345678,48225,BANKNIFTY27JAN60000CE,BANKNIFTY,0,2027-01-26,60000,0.05,30,CE,NFO-OPT,NFO\n"
)


@pytest.fixture(autouse=True)
def _reset_state():
    kc.reset_process_state()
    yield
    kc.reset_process_state()


def _exchange_reply(status, body):
    def reply(req):
        assert req.url.path == "/session/token"
        return httpx.Response(status, json=body) if body is not None else httpx.Response(status, text="<html>")
    return reply


# ── R7: rejected exchange ──────────────────────────────────────────────────────

def test_exchange_403_token_exception_is_kite_error_not_token_expired(tmp_path):
    body = {"status": "error", "error_type": "TokenException", "message": "Token is invalid or has expired."}
    client, repo = _make_client(tmp_path, Recorder(_exchange_reply(403, body)), logged_in=False)
    res = client.exchange_request_token(FAKE_REQ)
    assert res.reason == kc.REASON_KITE_ERROR
    assert "rejected the login" in res.message and "TokenException" in res.message
    assert repo.load() is None


def test_exchange_403_does_not_flag_an_existing_session(tmp_path):
    body = {"status": "error", "error_type": "TokenException", "message": "bad checksum"}
    client, repo = _make_client(tmp_path, Recorder(_exchange_reply(403, body)), logged_in=True)
    client.exchange_request_token(FAKE_REQ)
    assert client.session_state().status == kc.STATE_LOGGED_IN


def test_exchange_rejection_logs_redacted_kite_message(tmp_path, caplog):
    body = {"status": "error", "error_type": "InputException",
            "message": f"Invalid checksum for {FAKE_SECRET}"}
    client, _ = _make_client(tmp_path, Recorder(_exchange_reply(400, body)), logged_in=False)
    with caplog.at_level("WARNING"):
        res = client.exchange_request_token(FAKE_REQ)
    assert res.reason == kc.REASON_KITE_ERROR
    assert "Invalid checksum" in (res.message or "")
    _assert_no_secrets(res.message or "", caplog.text)


def test_exchange_unreadable_response(tmp_path):
    client, _ = _make_client(tmp_path, Recorder(_exchange_reply(500, None)), logged_in=False)
    res = client.exchange_request_token(FAKE_REQ)
    assert res.reason == kc.REASON_KITE_ERROR and "unreadable" in res.message


# ── C3: 429 keeps the rate-limit message ───────────────────────────────────────

def test_exchange_429_returns_rate_limit_message(tmp_path):
    body = {"status": "error", "error_type": "NetworkException", "message": "Too many requests"}
    client, repo = _make_client(tmp_path, Recorder(_exchange_reply(429, body)), logged_in=False)
    res = client.exchange_request_token(FAKE_REQ)
    assert res.reason == kc.REASON_KITE_ERROR
    assert res.message == kc._MSG_RATE_LIMIT
    assert repo.load() is None


def test_get_429_returns_the_same_rate_limit_message(tmp_path):
    rec = Recorder(lambda req: httpx.Response(429, json={"status": "error", "message": "slow down"}))
    client, _ = _make_client(tmp_path, rec)
    res = client.positions()
    assert res.reason == kc.REASON_KITE_ERROR and res.message == kc._MSG_RATE_LIMIT


# ── R8: single-flight instruments download ─────────────────────────────────────

def test_concurrent_first_of_day_instruments_calls_download_once(tmp_path):
    started = threading.Event()

    def slow_reply(req):
        started.set()
        time.sleep(0.3)            # the "20 s" download, shortened
        return httpx.Response(200, text=_CSV)

    rec = Recorder(slow_reply)
    client, _ = _make_client(tmp_path, rec)
    results: list = []

    def call():
        results.append(client.instruments_nfo())

    threads = [threading.Thread(target=call) for _ in range(4)]
    threads[0].start()
    started.wait(2)
    for t in threads[1:]:
        t.start()
    for t in threads:
        t.join(5)

    assert len(rec.requests) == 1, "only one thread may download the NFO master"
    assert len(results) == 4 and all(r.ok for r in results)
    assert all(r.data[0]["tradingsymbol"] == "BANKNIFTY27JAN60000CE" for r in results)


def test_failed_download_backs_off_for_waiting_threads(tmp_path):
    rec = Recorder(lambda req: httpx.Response(500, json={"status": "error", "message": "down"}))
    client, _ = _make_client(tmp_path, rec)
    first = client.instruments_nfo()
    second = client.instruments_nfo()
    assert not first.ok and not second.ok
    assert len(rec.requests) == 1, "a failed download is not retried within the back-off window"
