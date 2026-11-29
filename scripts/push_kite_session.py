"""F46 Phase 3 — re-send today's local Kite session to RITA prod (manual resend).

The local app pushes the session automatically after each successful Zerodha login. Use this
script when that push failed (prod was redeploying, network down) or prod lost the session.

Needs, in the environment: ``RITA_KITE_PUSH_URL`` (https:// prod base URL) and
``RITA_KITE_PUSH_KEY`` (at least 32 characters). Reads the local session through ``KiteSessionFileRepo`` and pushes it
with ``rita.services.kite_session_push``. Prints the outcome code only — never the token, the key
or the URL.

Usage:  python scripts/push_kite_session.py   (from any directory)
Exit code 0 when prod stored the session, 1 otherwise.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))   # any working directory

from rita.repositories.kite_session_file import KiteSessionFileRepo  # noqa: E402
from rita.services import kite_session_push  # noqa: E402


def main() -> int:
    session = KiteSessionFileRepo.from_settings().load()
    if session is None:
        outcome = kite_session_push.OUTCOME_NO_SESSION
    else:
        outcome = kite_session_push.push_kite_token(
            session.access_token.get_secret_value(), session.saved_at).outcome
    print(f"kite.token_push: {outcome}")
    return 0 if outcome == kite_session_push.OUTCOME_STORED else 1


if __name__ == "__main__":
    raise SystemExit(main())
