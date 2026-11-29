"""F46 Phase 1 — Kite Connect credential loader (direct Kite client, no fno-margin-fetch).

Each of ``KITE_API_KEY`` / ``KITE_API_SECRET`` / ``KITE_REDIRECT_URL`` is resolved
independently: the environment wins, then the git-ignored key file named by
``settings.integrations.kite_credentials_file`` (project-root relative). The file is
re-read on every call, so a key pasted while the server runs is picked up without a
restart.

F46 Phase 3 — receiver mode: ``KITE_API_SECRET`` is optional. With the API key alone the
credentials load (``api_secret is None``): read calls work against a session handed over by the
local app (``PUT /api/v1/kite/session``), while login start and the token exchange stay
``not_configured`` (they need ``can_exchange``). Production runs in receiver mode.

Secret hygiene: the API secret is held as ``SecretStr`` and excluded from ``repr``;
logs carry key *names* and their source (env/file) only, never a value. Credentials
are never Settings fields and never written anywhere by RITA.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

import structlog
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from rita.config import _PROJECT_ROOT, get_settings

log = structlog.get_logger()

ENV_API_KEY = "KITE_API_KEY"
ENV_API_SECRET = "KITE_API_SECRET"
ENV_REDIRECT_URL = "KITE_REDIRECT_URL"
_KEYS = (ENV_API_KEY, ENV_API_SECRET, ENV_REDIRECT_URL)


class KiteCredentials(BaseModel):
    """The user's own Kite Connect app credentials. Never logged, never returned by an API."""

    model_config = ConfigDict(frozen=True)

    api_key: str
    api_secret: Optional[SecretStr] = Field(default=None, repr=False)
    redirect_url: Optional[str] = None

    @property
    def can_exchange(self) -> bool:
        """True when the API secret is present (login start + request-token exchange)."""
        return self.api_secret is not None and bool(self.api_secret.get_secret_value())

    def secret_value(self) -> Optional[str]:
        """The API secret, or ``None`` in receiver mode. Never log the result."""
        return self.api_secret.get_secret_value() if self.api_secret is not None else None


def credentials_file_path() -> Path:
    """Absolute path of the configured key file (relative names resolve to the project root)."""
    p = Path(get_settings().integrations.kite_credentials_file)
    return p if p.is_absolute() else _PROJECT_ROOT / p


def _strip_quotes(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def parse_key_file(text: str) -> dict[str, str]:
    """Tiny KEY=VALUE parser: blank lines and ``#`` comments skipped, optional ``export ``
    prefix, surrounding whitespace and matching quotes stripped, `` #`` inline comment
    dropped on unquoted values. Only the three Kite keys are kept."""
    out: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        key, _, value = line.partition("=")
        key = key.strip()
        if key not in _KEYS:
            continue
        value = value.strip()
        if value[:1] in ("'", '"'):
            value = _strip_quotes(value)
        else:
            hash_at = value.find(" #")
            if hash_at >= 0:
                value = value[:hash_at].rstrip()
        out[key] = value.strip()
    return out


def _read_file_values() -> dict[str, str]:
    path = credentials_file_path()
    try:
        if not path.is_file():
            return {}
        return parse_key_file(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError) as exc:
        # Content-free: the path name is config, the error class is enough to diagnose.
        log.warning("kite.credentials_file_unreadable", file=path.name, error_type=type(exc).__name__)
        return {}


def _resolve_values() -> tuple[dict[str, str], dict[str, str]]:
    """Per-key merge: env first, then file. Returns (values, sources) — sources hold names only."""
    file_vals: Optional[dict[str, str]] = None
    values: dict[str, str] = {}
    sources: dict[str, str] = {}
    for key in _KEYS:
        env_val = (os.environ.get(key) or "").strip()
        if env_val:
            values[key] = env_val
            sources[key] = "env"
            continue
        if file_vals is None:
            file_vals = _read_file_values()
        file_val = (file_vals.get(key) or "").strip()
        if file_val:
            values[key] = file_val
            sources[key] = "file"
    return values, sources


def load_kite_credentials() -> Optional[KiteCredentials]:
    """Return the credentials, or ``None`` when the API key is empty.

    F46 P3: a missing ``KITE_API_SECRET`` gives receiver-mode credentials
    (``api_secret=None``; read calls only). A missing ``KITE_REDIRECT_URL`` does not make the
    app "not configured"; it only leaves ``redirect_url`` as ``None``. Never raises.
    """
    try:
        values, sources = _resolve_values()
    except Exception as exc:  # defensive: never let credential loading break a request
        log.warning("kite.credentials_load_failed", error_type=type(exc).__name__)
        return None
    api_key = values.get(ENV_API_KEY)
    api_secret = values.get(ENV_API_SECRET)
    if not api_key:
        log.debug("kite.credentials_missing", present=sorted(sources))
        return None
    log.debug("kite.credentials_loaded", sources=sources, receiver_mode=not api_secret)
    return KiteCredentials(
        api_key=api_key,
        api_secret=SecretStr(api_secret) if api_secret else None,
        redirect_url=values.get(ENV_REDIRECT_URL) or None,
    )


def load_kite_redirect_url() -> Optional[str]:
    """``KITE_REDIRECT_URL`` (env first, then file), or ``None``. Available even when the
    key/secret are missing, so status can still report the registered redirect. Never raises."""
    try:
        values, _ = _resolve_values()
    except Exception as exc:
        log.warning("kite.credentials_load_failed", error_type=type(exc).__name__)
        return None
    return values.get(ENV_REDIRECT_URL) or None
